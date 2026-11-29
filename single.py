"""
single.py — той самий запит без команди: ОДИН агент з усіма інструментами.

Еталон для compare.py: скільки коштує й триває те саме, коли немає ні
карток, ні протоколу, ні мережі між агентами. LangChain, як «Склад»;
слоган агент пише сам.

    python single.py

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

from langchain.agents import create_agent  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_core.tools import tool  # noqa: E402
from langchain_ollama import ChatOllama  # noqa: E402

from lab import otel, shop  # noqa: E402
from lab.lc_otel import OtelCallbacks  # noqa: E402

SYSTEM = (
    "Ти — помічник керівника інтернет-магазину; " + shop.DATA_RANGE + ". "
    "Числа бери ЛИШЕ з інструментів: sales_metric (metric — revenue, "
    "average_check, top_products або orders_count; start і end у форматі "
    "YYYY-MM-DD) і low_stock або stock_of для складу. Слоган пиши сам: одне "
    "коротке речення. Відповідай українською, коротким звітом."
)


@tool("sales_metric")
def sales_metric(metric: str, start: str | None = None, end: str | None = None) -> str:
    """Метрика продажів за період: виторг, середній чек, кількість, топ товарів."""
    plan = {"metric": metric, "start": start, "end": end}
    with otel.tool_span("sales_metric", plan) as sp:
        result = json.dumps(shop.compute_metric(plan), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


@tool("low_stock")
def low_stock() -> str:
    """Товари, яких лишилось не більше за поріг дозамовлення."""
    with otel.tool_span("low_stock") as sp:
        result = json.dumps(shop.low_stock(), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


@tool("stock_of")
def stock_of(product: str) -> str:
    """Скільки одиниць товару лишилось на складі."""
    with otel.tool_span("stock_of", {"product": product}) as sp:
        result = json.dumps(shop.stock_of(product), ensure_ascii=False)
        sp.set_attribute("gen_ai.tool.call.result", result)
        return result


LLM = ChatOllama(model=otel.MODEL, base_url=otel.OLLAMA_URL, reasoning=True,
                 num_ctx=otel.NUM_CTX, temperature=0, callbacks=[OtelCallbacks()])
AGENT = create_agent(model=LLM, tools=[sales_metric, low_stock, stock_of],
                     system_prompt=SYSTEM)


async def run(request: str) -> dict:
    started = time.monotonic()
    with otel.agent_span("single", **{"request.question": request}) as root:
        answer = ""
        async for step in AGENT.astream({"messages": [HumanMessage(request)]},
                                        stream_mode="updates"):
            for update in step.values():
                for m in (update or {}).get("messages", []):
                    if m.type == "ai" and m.content and not getattr(m, "tool_calls", None):
                        answer = str(m.content).strip()
        trace_id = format(root.get_span_context().trace_id, "032x")
    return {"report": answer, "trace_id": trace_id,
            "seconds": time.monotonic() - started}


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    from orchestrator import DEFAULT_REQUEST
    if not otel.ollama_is_up():
        print("  [!] Ollama не відповідає на", otel.OLLAMA_URL)
        sys.exit(1)
    otel.init_tracing("single")
    try:
        res = asyncio.run(run(DEFAULT_REQUEST))
    finally:
        otel.shutdown_tracing()
    print(f"\n  Запит: {DEFAULT_REQUEST}\n\n{res['report']}\n\n  {res['seconds']:.1f} с")
