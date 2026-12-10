"""
routes.py — агент «Маршрути», порт 9103. Власник — служба планування ліній.

Термін доставки рахує ТАБЛИЦЯ (cargo.transit_time), а не модель: порт
призначення знаходимо в запиті звичайним кодом, число беремо з
нормативу. Модель лише пише коротке повідомлення клієнтові з уже
готовим числом — один виклик, без міркувань про логістику.

Мультиагентність не означає, що кожен агент складний, — вона означає,
що в кожного своя відповідальність і свої дані: нормативи транзиту веде
інша служба, ніж журнал відправлень чи склад.

    python agents/routes.py

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

import requests  # noqa: E402
from a2a.helpers import new_text_part  # noqa: E402
from a2a.server.agent_execution import AgentExecutor, RequestContext  # noqa: E402
from a2a.server.events import EventQueue  # noqa: E402
from a2a.server.tasks import TaskUpdater  # noqa: E402

from lab import cargo, otel  # noqa: E402
from lab.a2a_kit import (  # noqa: E402
    fail_task, incoming_headers, make_card, progress, serve, skill, start_task,
)

PORT = 9103
NAME = "routes"

CARD = make_card(
    "Маршрути",
    "Знає нормативні терміни доставки фідерною лінією з Одеси й пише "
    "коротке повідомлення клієнтові про маршрут і термін.",
    PORT,
    [skill("transit_notice", "Термін доставки",
           "Нормативний термін доставки з Одеси до порту (Варна, Констанца, "
           "Стамбул, Пірей, Хайфа) і коротке повідомлення клієнтові.",
           ["маршрути", "терміни", "клієнти"],
           ["Який термін доставки до Варни?",
            "Напиши клієнтові, скільки йде контейнер до Пірея."])],
    outputs=("text/plain",),
)

SYSTEM = (
    "Ти — служба маршрутів логістичного оператора. Пиши українською, два "
    "речення: термін доставки й коротке повідомлення клієнтові. Термін бери "
    "ЛИШЕ з наданих даних, не вигадуй ні дат, ні цін, без емодзі."
)


def lookup(request: str) -> dict:
    """Інструмент: порт із запиту -> нормативний транзит. Детерміновано."""
    port = cargo.find_port(request) or request
    with otel.tool_span("transit_time", {"port": port}) as sp:
        result = cargo.transit_time(port)
        sp.set_attribute("gen_ai.tool.call.result",
                         json.dumps(result, ensure_ascii=False))
        return result


class Routes(AgentExecutor):
    async def execute(self, context: RequestContext,
                      event_queue: EventQueue) -> None:
        updater = await start_task(context, event_queue)
        request = context.get_user_input()
        with otel.agent_span(NAME, headers=incoming_headers(context),
                             **{"request.question": request}) as root:
            await progress(updater, "шукаю порт і норматив транзиту")
            transit = lookup(request)
            if not transit["found"]:
                # Порту немає в нормативі — не просимо модель вигадувати.
                await updater.add_artifact([new_text_part(
                    "Нормативу для цього порту немає. Відомі порти: "
                    + ", ".join(transit["known"]) + ".")], name="текст")
                await updater.complete()
                return
            await progress(updater, "пишу повідомлення клієнтові")
            try:
                out = await asyncio.to_thread(otel.chat, [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": f"Запит: {request}\nНорматив: "
                     + json.dumps(transit, ensure_ascii=False)}])
            except requests.RequestException as exc:
                await fail_task(updater, root, exc,
                                "Модель тимчасово недоступна, спробуйте пізніше.")
                return
            await updater.add_artifact([new_text_part(out["text"].strip())],
                                       name="текст")
            await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    otel.init_tracing("agent-routes")
    serve(CARD, Routes(), PORT)
