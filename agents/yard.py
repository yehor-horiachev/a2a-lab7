"""
yard.py — агент «Склад терміналу», порт 9102. LangChain / LangGraph (Лекція 6).

Власник — служба складу терміналу: знає, скільки ПОРОЖНІХ контейнерів
кожного типу стоїть на майданчику і що час підвезти з депо.

Усередині — ReAct-агент create_agent з двома інструментами. Зовні — та
сама картка й той самий протокол, що й у «Відправлень» на чистому Python.
Оркестратор різниці не бачить: для нього агент — це картка й адреса.

Адаптер між фреймворком і протоколом — у execute(): кроки графа стають
статусами задачі A2A, фінальна відповідь — артефактом. Так само
загортають агента на будь-якому фреймворку.

    python agents/yard.py

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

from a2a.helpers import new_data_part, new_text_part  # noqa: E402
from a2a.server.agent_execution import AgentExecutor, RequestContext  # noqa: E402
from a2a.server.events import EventQueue  # noqa: E402
from a2a.server.tasks import TaskUpdater  # noqa: E402
from langchain.agents import create_agent  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_core.tools import tool  # noqa: E402
from langchain_ollama import ChatOllama  # noqa: E402

from lab import otel, cargo  # noqa: E402
from lab.lc_otel import OtelCallbacks  # noqa: E402
from lab.a2a_kit import (  # noqa: E402
    fail_task, incoming_headers, make_card, progress, serve,
    skill, start_task,
)

PORT = int(os.getenv("YARD_PORT", "9102"))     # trust.py піднімає другий
NAME = "yard"
# Крок 6: якщо задати змінну YARD_KEY, агент вимагатиме ключ.
API_KEY = os.getenv("YARD_KEY") or None

CARD = make_card(
    "Склад терміналу",
    "Знає, скільки порожніх контейнерів кожного типу стоїть на складі "
    "терміналу і яких час підвезти з депо.",
    PORT,
    [skill("empty_equipment", "Порожні контейнери",
           "Скільки порожніх контейнерів типу 20DC, 40DC, 40HC, 20RF, 40RF чи "
           "FLATRACK на складі і яких бракує — залишок не більший за поріг.",
           ["склад", "контейнери", "обладнання"],
           ["Скільки порожніх 40HC на складі?",
            "Яких порожніх контейнерів бракує на складі?"])],
    api_key=bool(API_KEY),
)

SYSTEM = (
    "Ти — агент складу контейнерного терміналу. Відповідай українською, "
    "стисло, одним-двома реченнями. Кількість контейнерів бери ЛИШЕ з "
    "інструментів stock_of і low_stock, нічого не вигадуй. Перелічуючи "
    "типи, називай залишок кожного. Якщо такого типу немає — так і скажи."
)


# ── Інструменти: детерміновані, як і у «Відправлень»─────────────────
@tool("stock_of")
def stock_of_tool(container_type: str) -> str:
    """Скільки порожніх контейнерів типу на складі. container_type — напр. 40HC."""
    with otel.tool_span("stock_of", {"container_type": container_type}) as sp:
        result = json.dumps(cargo.stock_of(container_type), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


@tool("low_stock")
def low_stock_tool() -> str:
    """Типи порожніх контейнерів, яких не більше за поріг: що підвезти з депо."""
    with otel.tool_span("low_stock") as sp:
        result = json.dumps(cargo.low_stock(), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


# reasoning=True, а не False, як у Лекції 6. Там була qwen3:8b; qwen3:4b
# з reasoning=False НЕ перестає міркувати — роздуми англійською протікають
# просто у відповідь, далі тег </think> і лише тоді текст (перевірено, та
# сама вада, що в ЛР6). З True міркування йдуть окремим полем.
LLM = ChatOllama(model=otel.MODEL, base_url=otel.OLLAMA_URL, reasoning=True,
                 num_ctx=otel.NUM_CTX, temperature=0, callbacks=[OtelCallbacks()])
AGENT = create_agent(model=LLM, tools=[stock_of_tool, low_stock_tool],
                     system_prompt=SYSTEM)


class Yard(AgentExecutor):
    async def execute(self, context: RequestContext,
                      event_queue: EventQueue) -> None:
        updater = await start_task(context, event_queue)
        question = context.get_user_input()
        with otel.agent_span(NAME, headers=incoming_headers(context),
                             **{"request.question": question}) as root:
            answer, tool_results = "", []
            try:
                # stream_mode="updates": по події на кожен крок графа.
                async for step in AGENT.astream(
                        {"messages": [HumanMessage(question)]},
                        stream_mode="updates"):
                    for node, update in step.items():
                        for m in (update or {}).get("messages", []):
                            if getattr(m, "tool_calls", None):
                                for tc in m.tool_calls:
                                    await progress(updater, f"викликаю інструмент {tc['name']}")
                            elif m.type == "tool":
                                tool_results.append(json.loads(m.content))
                            elif m.type == "ai" and m.content:
                                answer = str(m.content).strip()
            except Exception as exc:                    # noqa: BLE001
                await fail_task(updater, root, exc,
                                "Склад терміналу тимчасово не відповідає, спробуйте пізніше.")
                return
            parts = [new_text_part(answer or "Немає відповіді.")]
            if tool_results:
                # Дані інструментів — окремою частиною: іншому агентові не
                # треба вичитувати числа з тексту.
                parts.append(new_data_part(
                    tool_results[0] if len(tool_results) == 1 else tool_results))
            await updater.add_artifact(parts, name="відповідь")
            await updater.complete()

    async def cancel(self, context: RequestContext, event_queue: EventQueue) -> None:
        await TaskUpdater(event_queue, context.task_id, context.context_id).cancel()


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    otel.init_tracing("agent-yard")
    serve(CARD, Yard(), PORT, api_key=API_KEY)
