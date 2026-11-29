"""
warehouse.py — агент «Склад», порт 9102. LangChain / LangGraph (Лекція 6).

Усередині — ReAct-агент create_agent з двома інструментами. Зовні — та
сама картка й той самий протокол, що й в Аналітика на чистому Python.
Оркестратор різниці не бачить: для нього агент — це картка й адреса.

Адаптер між фреймворком і протоколом — у execute(): кроки графа стають
статусами задачі A2A, фінальна відповідь — артефактом. Так само
загортають агента на будь-якому фреймворку.

    python agents/warehouse.py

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

from lab import otel, shop  # noqa: E402
from lab.lc_otel import OtelCallbacks  # noqa: E402
from lab.a2a_kit import (  # noqa: E402
    fail_task, incoming_headers, make_card, progress, serve,
    skill, start_task,
)

PORT = int(os.getenv("WAREHOUSE_PORT", "9102"))     # trust.py піднімає другий
NAME = "warehouse"
# Крок 6: якщо задати змінну WAREHOUSE_KEY, агент вимагатиме ключ.
API_KEY = os.getenv("WAREHOUSE_KEY") or None

CARD = make_card(
    "Склад",
    "Знає залишки товарів інтернет-магазину і що час дозамовити.",
    PORT,
    [skill("stock", "Залишки на складі",
           "Скільки одиниць товару лишилось і які товари закінчуються — "
           "залишок не більший за поріг дозамовлення.",
           ["склад", "залишки", "дозамовлення"],
           ["Скільки лишилось навушників?", "Що закінчується на складі?"])],
    api_key=bool(API_KEY),
)

SYSTEM = (
    "Ти — агент складу інтернет-магазину. Відповідай українською, стисло, "
    "одним-двома реченнями. Залишки бери ЛИШЕ з інструментів stock_of і "
    "low_stock, нічого не вигадуй. Перелічуючи товари, називай залишок "
    "кожного. Якщо товару немає в каталозі — так і скажи."
)


# ── Інструменти: детерміновані, як і в Аналітика ─────────────────
@tool("stock_of")
def stock_of_tool(product: str) -> str:
    """Скільки одиниць товару лишилось на складі. product — назва товару."""
    with otel.tool_span("stock_of", {"product": product}) as sp:
        result = json.dumps(shop.stock_of(product), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


@tool("low_stock")
def low_stock_tool() -> str:
    """Товари, яких лишилось не більше за поріг дозамовлення: що дозамовити."""
    with otel.tool_span("low_stock") as sp:
        result = json.dumps(shop.low_stock(), ensure_ascii=False)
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


class Warehouse(AgentExecutor):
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
                                "Склад тимчасово не відповідає, спробуйте пізніше.")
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
    otel.init_tracing("agent-warehouse")
    serve(CARD, Warehouse(), PORT, api_key=API_KEY)
