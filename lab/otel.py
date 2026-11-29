"""
otel.py — трасування агентів за стандартом OpenTelemetry (див. Лекцію 9).

Нове порівняно з Лекцією 9 — агенти живуть у РІЗНИХ процесах. Щоб їхні
спани склалися в одне дерево, контекст трейсу треба передати разом із
запитом A2A. Це звичайний HTTP-заголовок `traceparent`:

    оркестратор: inject_headers()  ->  {"traceparent": "00-<trace>-<span>-01"}
    агент:       agent_span(..., headers=заголовки запиту)  ->  той самий трейс

Якщо Phoenix не запущено, трасування вимикається тихо: усе, крім
compare.py, працює без нього. Трейси — після `docker compose up -d`.

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager

import requests
from opentelemetry import propagate, trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.semconv._incubating.attributes import gen_ai_attributes as ai
from opentelemetry.trace import SpanKind

PHOENIX_URL = os.getenv("PHOENIX_URL", "http://localhost:6006")
# У Phoenix OTLP-over-HTTP — на 6006/v1/traces, а не на 4318 (Лекція 9).
OTLP_ENDPOINT = os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
                          f"{PHOENIX_URL}/v1/traces")
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434")
MODEL = os.getenv("LECTURE_MODEL", "qwen3:4b")
# Без num_ctx Ollama бере 131 072 токени контексту й з'їжджає на процесор.
NUM_CTX = int(os.getenv("LECTURE_NUM_CTX", "8192"))

TRACER = "lecture-10"
_provider: TracerProvider | None = None


def init_tracing(service_name: str) -> bool:
    """
    Увімкнути експорт трейсів для цього процесу. Кожен агент — окремий
    процес і окремий service.name: так у Phoenix видно, хто що робив.

    Повертає True, якщо трейси підуть у Phoenix.
    """
    global _provider
    if _provider is not None:
        return True
    if not phoenix_is_up():
        return False
    _provider = TracerProvider(resource=Resource.create({
        "service.name": service_name,
        "deployment.environment.name": os.getenv("ENVIRONMENT", "lecture"),
    }))
    _provider.add_span_processor(
        BatchSpanProcessor(OTLPSpanExporter(endpoint=OTLP_ENDPOINT)))
    trace.set_tracer_provider(_provider)
    return True


def shutdown_tracing() -> None:
    """Дочекатися відправки. Без цього останні спани губляться."""
    if _provider is not None:
        _provider.shutdown()


# ══════════════════════════════════════════════════════════════════
# Контекст трейсу через межу процесу
# ══════════════════════════════════════════════════════════════════
def inject_headers() -> dict[str, str]:
    """
    Поточний контекст трейсу як HTTP-заголовки. Порожній словник, якщо
    трасування вимкнене, — тоді й передавати нічого.
    """
    headers: dict[str, str] = {}
    propagate.inject(headers)
    return headers


# ══════════════════════════════════════════════════════════════════
# Спани
# ══════════════════════════════════════════════════════════════════
@contextmanager
def agent_span(agent_name: str, *, headers: dict | None = None,
               remote: bool = False, **attributes):
    """
    Спан агента за конвенціями GenAI: "invoke_agent <ім'я>".

    headers — заголовки вхідного запиту A2A. Якщо там є traceparent,
    спан стає дитиною спана того, хто покликав, — у ІНШОМУ процесі.

    remote=True — це ми кличемо ЧУЖОГО агента по мережі. Тоді за
    конвенціями спан має тип CLIENT, а не INTERNAL.
    """
    tracer = trace.get_tracer(TRACER)
    parent = propagate.extract(headers) if headers else None
    kind = SpanKind.CLIENT if remote else SpanKind.INTERNAL
    with tracer.start_as_current_span(f"invoke_agent {agent_name}",
                                      context=parent, kind=kind) as sp:
        sp.set_attribute(ai.GEN_AI_OPERATION_NAME, "invoke_agent")
        sp.set_attribute(ai.GEN_AI_AGENT_NAME, agent_name)
        for k, v in attributes.items():
            sp.set_attribute(k, v)
        yield sp


@contextmanager
def tool_span(tool_name: str, arguments: object = None):
    """Спан інструмента: без gen_ai.operation.name Phoenix показує UNKNOWN."""
    tracer = trace.get_tracer(TRACER)
    with tracer.start_as_current_span(f"execute_tool {tool_name}") as sp:
        sp.set_attribute(ai.GEN_AI_OPERATION_NAME, "execute_tool")
        sp.set_attribute(ai.GEN_AI_TOOL_NAME, tool_name)
        if arguments is not None:
            sp.set_attribute(ai.GEN_AI_TOOL_CALL_ARGUMENTS,
                             json.dumps(arguments, ensure_ascii=False, default=str))
        yield sp


@contextmanager
def span(name: str, **attributes):
    """Звичайний спан для власних етапів — без семантики GenAI."""
    tracer = trace.get_tracer(TRACER)
    with tracer.start_as_current_span(name) as sp:
        for k, v in attributes.items():
            sp.set_attribute(k, v)
        yield sp


# ══════════════════════════════════════════════════════════════════
# Виклик моделі як спан
# ══════════════════════════════════════════════════════════════════
def chat(messages: list[dict], model: str = MODEL, *, timeout: float = 300,
         temperature: float | None = None, think: bool | None = None,
         record_content: bool = True) -> dict:
    """
    Один виклик моделі, загорнутий у спан "chat <модель>".

    Повертає text, input_tokens, output_tokens, seconds.

    Виклик БЛОКУЮЧИЙ. В асинхронному агенті його запускають через
    asyncio.to_thread — інакше, поки модель думає, сервер агента не
    відповість нікому: ні на скасування, ні навіть на запит картки.
    """
    tracer = trace.get_tracer(TRACER)
    with tracer.start_as_current_span(f"chat {model}",
                                      kind=SpanKind.CLIENT) as sp:
        sp.set_attribute(ai.GEN_AI_OPERATION_NAME, "chat")
        sp.set_attribute(ai.GEN_AI_PROVIDER_NAME, "ollama")
        sp.set_attribute(ai.GEN_AI_REQUEST_MODEL, model)
        # Свої атрибути — під ollama.*, а не під gen_ai.* (Лекція 9).
        sp.set_attribute("ollama.request.num_ctx", NUM_CTX)
        options: dict = {"num_ctx": NUM_CTX}
        if temperature is not None:
            options["temperature"] = temperature
            sp.set_attribute(ai.GEN_AI_REQUEST_TEMPERATURE, temperature)
        if record_content:
            sp.set_attribute(ai.GEN_AI_INPUT_MESSAGES, json.dumps(
                [{"role": m["role"], "parts": [{"type": "text", "content": m["content"]}]}
                 for m in messages], ensure_ascii=False))
        payload = {"model": model, "messages": messages, "stream": False,
                   "options": options}
        if think is not None:
            payload["think"] = think
            sp.set_attribute("ollama.request.think", think)

        started = time.monotonic()
        # Помилку не ловимо: виняток, що вилітає зі спана, SDK запише сам.
        r = requests.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        seconds = time.monotonic() - started

        text = data.get("message", {}).get("content", "")
        inp = int(data.get("prompt_eval_count", 0))
        out = int(data.get("eval_count", 0))
        reason = data.get("done_reason") or "stop"
        sp.set_attribute(ai.GEN_AI_RESPONSE_MODEL, data.get("model", model))
        sp.set_attribute(ai.GEN_AI_USAGE_INPUT_TOKENS, inp)
        sp.set_attribute(ai.GEN_AI_USAGE_OUTPUT_TOKENS, out)
        sp.set_attribute(ai.GEN_AI_RESPONSE_FINISH_REASONS, [reason])
        if record_content:
            sp.set_attribute(ai.GEN_AI_OUTPUT_MESSAGES, json.dumps(
                [{"role": "assistant", "parts": [{"type": "text", "content": text}],
                  "finish_reason": reason}], ensure_ascii=False))
        return {"text": text, "input_tokens": inp, "output_tokens": out,
                "seconds": seconds}


def extract_json(text: str):
    """
    Дістати ОСТАННІЙ JSON-об'єкт або масив із відповіді моделі.

    qwen3 інколи міркує просто у відповіді, і JSON там двічі — у роздумах
    і після них. Відповідь — те, що модель сказала наостанок (ЛР6).
    """
    if "</think>" in text:
        text = text.rsplit("</think>", 1)[1]
    text = text.replace("```json", "").replace("```", "")
    decoder, found, i = json.JSONDecoder(), None, 0
    while i < len(text):
        if text[i] in "{[":
            try:
                obj, end = decoder.raw_decode(text, i)
            except json.JSONDecodeError:
                i += 1
                continue
            found, i = obj, end
            continue
        i += 1
    if found is None:
        raise ValueError(f"у відповіді немає JSON: {text[:200]!r}")
    return found


# ══════════════════════════════════════════════════════════════════
# Перевірки середовища
# ══════════════════════════════════════════════════════════════════
def ollama_is_up() -> bool:
    try:
        return requests.get(f"{OLLAMA_URL}/api/version", timeout=3).ok
    except requests.RequestException:
        return False


def phoenix_is_up() -> bool:
    try:
        return requests.get(f"{PHOENIX_URL}/healthz", timeout=2).ok
    except requests.RequestException:
        return False


def model_is_pulled(model: str = MODEL) -> bool:
    try:
        tags = requests.get(f"{OLLAMA_URL}/api/tags", timeout=5).json()
    except (requests.RequestException, ValueError):
        return False
    return model in {m.get("name") for m in tags.get("models", [])}
