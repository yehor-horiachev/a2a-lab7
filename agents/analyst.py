"""
analyst.py — агент «Аналітик продажів», порт 9101.

Без фреймворку: звичайний Python і модель через Ollama. Це той самий
агент, що в ЛР6 — план, інструмент, відповідь, — тепер за протоколом
A2A. Хто його кличе, не знає й не мусить знати, як він влаштований:
йому видно лише картку й адресу.

Нове порівняно з ЛР6: якщо в питанні немає періоду, агент НЕ вгадує, а
перепитує — задача переходить у стан INPUT_REQUIRED, і клієнт відповідає
в ту саму задачу. У ЛР6 модель упевнено підставляла 2024 рік; протокол
дає законний спосіб спитати.

    python agents/analyst.py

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
from a2a.helpers import get_message_text, new_data_part, new_text_message, new_text_part  # noqa: E402
from a2a.server.agent_execution import AgentExecutor, RequestContext  # noqa: E402
from a2a.server.events import EventQueue  # noqa: E402
from a2a.server.tasks import TaskUpdater  # noqa: E402
from a2a.types.a2a_pb2 import TaskState  # noqa: E402

from lab import otel, shop  # noqa: E402
from lab.a2a_kit import (  # noqa: E402
    fail_task, incoming_headers, make_card, progress, serve, skill, start_task,
)

PORT = 9101
NAME = "analyst"

CARD = make_card(
    "Аналітик продажів",
    "Рахує метрики продажів інтернет-магазину за замовленнями. "
    + shop.DATA_RANGE.capitalize() + ".",
    PORT,
    [skill("sales_metrics", "Метрики продажів",
           "Виторг, середній чек, кількість замовлень і найпопулярніші "
           "товари за період. Якщо період не названо — перепитає.",
           ["продажі", "аналітика", "метрики"],
           ["Який виторг у лютому?",
            "Який середній чек за січень і лютий 2026 року?",
            "Які товари продаються найкраще за весь час?"])],
)

PLAN_SYSTEM = (
    "Ти розбираєш питання про продажі інтернет-магазину; "
    + shop.DATA_RANGE + ". "
    'Відповідай ЛИШЕ JSON виду {"metric": "...", "start": "YYYY-MM-DD", '
    '"end": "YYYY-MM-DD"}. Поле metric — одне з: '
    + ", ".join(shop.METRICS) + ". "
    "Якщо названо місяць без року, рік — 2026. "
    "Якщо сказано «за весь час» чи «загалом», став start 2026-01-01 і "
    "end 2026-02-28. Якщо період у питанні НЕ названо, став start і end "
    "рівними null — не вигадуй його. Без пояснень, без markdown."
)

ANSWER_SYSTEM = (
    "Відповідай українською, одним-двома реченнями. Числа бери ЛИШЕ з "
    "наданих даних, нічого не перераховуй і не округлюй."
)


def make_plan(question: str) -> dict:
    out = otel.chat([{"role": "system", "content": PLAN_SYSTEM},
                     {"role": "user", "content": question}])
    plan = otel.extract_json(out["text"])
    if not isinstance(plan, dict):
        raise ValueError(f"план — не об'єкт JSON: {plan!r}")
    return plan


def compute(plan: dict) -> dict:
    with otel.tool_span("compute_metric", plan) as sp:
        result = shop.compute_metric(plan)
        sp.set_attribute("gen_ai.tool.call.result",
                         json.dumps(result, ensure_ascii=False))
        return result


def make_answer(question: str, result: dict) -> str:
    out = otel.chat([
        {"role": "system", "content": ANSWER_SYSTEM},
        {"role": "user", "content": f"Питання: {question}\n"
                                    f"Пораховано: {json.dumps(result, ensure_ascii=False)}"}])
    return out["text"].strip()


class Analyst(AgentExecutor):
    async def execute(self, context: RequestContext,
                      event_queue: EventQueue) -> None:
        updater = await start_task(context, event_queue)
        task = context.current_task
        resumed = (task is not None
                   and task.status.state == TaskState.TASK_STATE_INPUT_REQUIRED)
        question = context.get_user_input()
        if resumed:
            # Відповідь на уточнення доповнює ПЕРШЕ питання цієї задачі.
            question = f"{get_message_text(task.history[0])} ({question})"

        with otel.agent_span(NAME, headers=incoming_headers(context),
                             **{"request.question": question}) as root:
            try:
                await progress(updater, "складаю план: що порахувати")
                # Модель — блокуючий виклик; у потоці, щоб сервер агента
                # тим часом відповідав іншим (див. otel.chat).
                plan = await asyncio.to_thread(make_plan, question)

                no_period = plan.get("start") is None and plan.get("end") is None
                if no_period and not resumed:
                    root.set_attribute("request.clarification", True)
                    await updater.requires_input(new_text_message(
                        "За який період? " + shop.DATA_RANGE.capitalize() + ".",
                        task_id=updater.task_id, context_id=updater.context_id))
                    return

                await progress(updater, "рахую")
                result = compute(plan)
                await progress(updater, "оформлюю відповідь")
                answer = await asyncio.to_thread(make_answer, question, result)
            except ValueError as exc:
                # Модель повернула не JSON чи вигадала метрику: це стан
                # задачі FAILED з поясненням, а не виняток транспорту.
                await fail_task(updater, root, exc,
                                f"Не вдалося розібрати питання: {exc}")
                return
            except requests.RequestException as exc:
                await fail_task(updater, root, exc,
                                "Модель тимчасово недоступна, спробуйте пізніше.")
                return

            # Два представлення результату: текст — для людини, дані — для
            # іншого агента. json.loads(json.dumps()) — кортежі в списки.
            data = json.loads(json.dumps(result, ensure_ascii=False))
            await updater.add_artifact([new_text_part(answer), new_data_part(data)],
                                       name="відповідь")
            await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        # Генерація в Ollama, що вже йде, від цього не зупиниться: задачу
        # A2A скасовано, а потік із викликом моделі доробить своє.
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    otel.init_tracing("agent-analyst")
    serve(CARD, Analyst(), PORT)
