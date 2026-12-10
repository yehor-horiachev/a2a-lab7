"""
lc_otel.py — трасування викликів моделі всередині LangChain/LangGraph.

LangChain сам нічого не пише в OpenTelemetry, тож чіпляємося до його
хуків (callbacks) і пишемо спани chat за конвенціями GenAI — з токенами
й повідомленнями у форматі parts. Використовують агент «Склад терміналу» і
одноагентний варіант (single.py).

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import json

from langchain_core.callbacks import BaseCallbackHandler
from opentelemetry import trace
from opentelemetry.semconv._incubating.attributes import gen_ai_attributes as ai
from opentelemetry.trace import SpanKind, Status, StatusCode

from lab import otel

_ROLES = {"system": "system", "human": "user", "ai": "assistant", "tool": "tool"}


def _parts(message) -> list[dict]:
    """Повідомлення LangChain -> частини за конвенціями GenAI."""
    parts = []
    if message.type == "tool":
        parts.append({"type": "tool_call_response", "id": message.tool_call_id,
                      "response": str(message.content)})
    elif message.content:
        parts.append({"type": "text", "content": str(message.content)})
    for tc in getattr(message, "tool_calls", None) or []:
        parts.append({"type": "tool_call", "id": tc.get("id"),
                      "name": tc["name"], "arguments": tc.get("args")})
    return parts


class OtelCallbacks(BaseCallbackHandler):
    """
    LangChain сам нічого не пише в OpenTelemetry. Без цього обробника
    виклики моделі всередині агента — чорна скринька навіть для його
    власника: у трейсі лише інструменти, без токенів і без промптів.

    ПАСТКА. Обробник, переданий через config в агента create_agent, до
    моделі НЕ доходить (перевірено: langchain 1.4.3, і синхронний, і
    асинхронний — жодного виклику). Тому чіпляємо його прямо до моделі,
    а батьківський спан беремо з поточного контексту — це invoke_agent
    того запиту, що зараз виконується.
    """

    def __init__(self):
        self.spans = {}

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        sp = trace.get_tracer(otel.TRACER).start_span(
            f"chat {otel.MODEL}", kind=SpanKind.CLIENT)
        sp.set_attribute(ai.GEN_AI_OPERATION_NAME, "chat")
        sp.set_attribute(ai.GEN_AI_PROVIDER_NAME, "ollama")
        sp.set_attribute(ai.GEN_AI_REQUEST_MODEL, otel.MODEL)
        sp.set_attribute(ai.GEN_AI_INPUT_MESSAGES, json.dumps(
            [{"role": _ROLES.get(m.type, m.type), "parts": _parts(m)}
             for m in messages[0]], ensure_ascii=False, default=str))
        self.spans[run_id] = sp

    def on_llm_end(self, response, *, run_id, **kwargs):
        sp = self.spans.pop(run_id, None)
        if sp is None:
            return
        msg = response.generations[0][0].message
        usage = getattr(msg, "usage_metadata", None) or {}
        reason = (msg.response_metadata or {}).get("done_reason") or "stop"
        sp.set_attribute(ai.GEN_AI_USAGE_INPUT_TOKENS, usage.get("input_tokens", 0))
        sp.set_attribute(ai.GEN_AI_USAGE_OUTPUT_TOKENS, usage.get("output_tokens", 0))
        sp.set_attribute(ai.GEN_AI_RESPONSE_FINISH_REASONS, [reason])
        sp.set_attribute(ai.GEN_AI_OUTPUT_MESSAGES, json.dumps(
            [{"role": "assistant", "parts": _parts(msg), "finish_reason": reason}],
            ensure_ascii=False, default=str))
        sp.end()

    def on_llm_error(self, error, *, run_id, **kwargs):
        sp = self.spans.pop(run_id, None)
        if sp is not None:
            sp.set_status(Status(StatusCode.ERROR, str(error)))
            sp.record_exception(error)
            sp.end()
