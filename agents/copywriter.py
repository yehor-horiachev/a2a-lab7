"""
copywriter.py — агент «Копірайтер», порт 9103.

Найпростіший можливий агент: жодних інструментів, один виклик моделі.
Мультиагентність не означає, що кожен агент складний, — вона означає,
що в кожного своя відповідальність і свій власник.

    python agents/copywriter.py

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

import requests  # noqa: E402
from a2a.helpers import new_text_part  # noqa: E402
from a2a.server.agent_execution import AgentExecutor, RequestContext  # noqa: E402
from a2a.server.events import EventQueue  # noqa: E402
from a2a.server.tasks import TaskUpdater  # noqa: E402

from lab import otel  # noqa: E402
from lab.a2a_kit import (  # noqa: E402
    fail_task, incoming_headers, make_card, progress, serve, skill, start_task,
)

PORT = 9103
NAME = "copywriter"

CARD = make_card(
    "Копірайтер",
    "Пише короткі рекламні тексти й слогани для товарів інтернет-магазину.",
    PORT,
    [skill("promo_text", "Рекламний текст",
           "Слоган або короткий рекламний текст для товару чи акції.",
           ["маркетинг", "реклама", "текст"],
           ["Придумай слоган для навушників.",
            "Напиши два речення реклами кавоварки."])],
    outputs=("text/plain",),
)

SYSTEM = (
    "Ти — копірайтер інтернет-магазину. Пиши українською. Якщо просять "
    "слоган — одне коротке речення без лапок і без емодзі. Ціни й "
    "кількості не вигадуй."
)


class Copywriter(AgentExecutor):
    async def execute(self, context: RequestContext,
                      event_queue: EventQueue) -> None:
        updater = await start_task(context, event_queue)
        request = context.get_user_input()
        with otel.agent_span(NAME, headers=incoming_headers(context),
                             **{"request.question": request}) as root:
            await progress(updater, "пишу текст")
            try:
                out = await asyncio.to_thread(otel.chat, [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": request}])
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
    otel.init_tracing("agent-copywriter")
    serve(CARD, Copywriter(), PORT)
