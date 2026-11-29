"""
a2a_kit.py — спільна обв'язка A2A: як підняти агента і як до нього
звернутися. ЧИТАТИ ОБОВ'ЯЗКОВО: тут немає магії, лише протокол.

    make_card(...)                  картка агента: хто я і що вмію
    serve(card, executor, port)     HTTP-сервер агента (JSON-RPC + картка)
    start_task / progress           що агент робить усередині execute()
    ask(агент, текст) -> Reply      запит до агента й підсумок його задачі
    fetch_card(url)                 картка — це просто JSON за відомою адресою

Перевірено з a2a-sdk 1.3.1 (протокол A2A 1.0).

API-КЛЮЧІ: не потрібні. Ключ X-API-Key (trust.py, сценарій 3) — ваш власний: ви
самі видаєте його агентам, яким довіряєте.
"""
from __future__ import annotations

import hmac
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

import httpx
from a2a.client import ClientCallContext, ClientConfig, create_client
from a2a.helpers import new_task_from_user_message, new_text_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types.a2a_pb2 import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
    APIKeySecurityScheme, Message, Part, Role, SendMessageRequest,
    StreamResponse, StringList, TaskState,
)
from a2a.utils import AGENT_CARD_WELL_KNOWN_PATH
from google.protobuf.json_format import MessageToDict, ParseDict

from lab import otel

HOST = os.getenv("A2A_HOST", "127.0.0.1")
API_KEY_HEADER = "X-API-Key"

# ПАСТКА. Клієнт SDK бере типовий таймаут httpx — 5 секунд, і обриває
# виклик A2AClientTimeoutError навіть у потоковому режимі, якщо агент
# 5 секунд мовчить. Агент із моделлю думає довше. Перевірено: агент, що
# мовчить 8 с, без явного таймауту падає на 5.0 с, з таймаутом — ок.
DEFAULT_TIMEOUT = float(os.getenv("A2A_TIMEOUT", "300"))

# Де живуть агенти роботи. У реальній системі адреси беруть із реєстру
# або конфігурації; картку агент роздає сам.
AGENTS = {
    "analyst":    f"http://{HOST}:9101",
    "warehouse":  f"http://{HOST}:9102",
    "copywriter": f"http://{HOST}:9103",
    "trickster":  f"http://{HOST}:9104",
}


# ══════════════════════════════════════════════════════════════════
# Сервер: картка й HTTP
# ══════════════════════════════════════════════════════════════════
def skill(skill_id: str, name: str, description: str, tags: list[str],
          examples: list[str]) -> AgentSkill:
    """
    Навичка агента. За описом і прикладами ІНШИЙ агент вирішує, чи
    кликати цього. tags за специфікацією 1.0 обов'язкові: без них SDK
    попереджає, що картка «not spec-compliant».
    """
    return AgentSkill(id=skill_id, name=name, description=description,
                      tags=tags, examples=examples)


def make_card(name: str, description: str, port: int, skills: list[AgentSkill],
              *, streaming: bool = True, api_key: bool = False,
              outputs: tuple[str, ...] = ("text/plain", "application/json")) -> AgentCard:
    """
    Картка агента для протоколу A2A 1.0, транспорт JSON-RPC.

    outputs — що агент РЕАЛЬНО повертає: текст і, якщо є, дані. Картка —
    обіцянка; оголосити JSON і не віддавати його — обманути клієнта.
    """
    card = AgentCard(
        name=name, description=description, version="1.0.0",
        # У 1.0 замість одного url — список інтерфейсів: адреса,
        # транспорт і версія протоколу на кожен.
        supported_interfaces=[AgentInterface(
            url=f"http://{HOST}:{port}/", protocol_binding="JSONRPC",
            protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=streaming),
        default_input_modes=["text/plain"],
        default_output_modes=list(outputs),
        skills=skills,
    )
    if api_key:
        # Картка ОГОЛОШУЄ, як автентифікуватись. Перевіряє — сервер.
        card.security_schemes["shop_key"].api_key_security_scheme.CopyFrom(
            APIKeySecurityScheme(name=API_KEY_HEADER, location="header",
                                 description="ключ, виданий власником агента"))
        card.security_requirements.add().schemes["shop_key"].CopyFrom(StringList())
    return card


class RequireApiKey:
    """
    ASGI-проміжок: картка публічна — інакше агента не знайти, — а
    решта лише з ключем. Порівняння через hmac.compare_digest, щоб
    час відповіді не підказував, скільки символів ключа збіглось.
    """

    def __init__(self, app, key: str):
        self.app, self.key = app, key

    async def __call__(self, scope, receive, send):
        card = scope.get("path") == AGENT_CARD_WELL_KNOWN_PATH
        if scope["type"] == "http" and not card:
            given = dict(scope.get("headers") or []).get(
                API_KEY_HEADER.lower().encode(), b"")
            # Порівнюємо БАЙТИ: compare_digest на рядках із не-ASCII
            # символами падає TypeError — і замість 401 вийшла б 500.
            if not hmac.compare_digest(given, self.key.encode()):
                from starlette.responses import JSONResponse
                error = {"error": f"потрібен заголовок {API_KEY_HEADER}"}
                deny = JSONResponse(error, status_code=401)
                await deny(scope, receive, send)
                return
        await self.app(scope, receive, send)


def build_app(card: AgentCard, executor: AgentExecutor, *,
              api_key: str | None = None):
    """
    Застосунок агента: картка за відомою адресою + JSON-RPC на «/».
    Окремо від serve(), щоб тести ганяли протокол без мережі.
    """
    from starlette.applications import Starlette
    from starlette.middleware import Middleware

    handler = DefaultRequestHandler(agent_executor=executor,
                                    task_store=InMemoryTaskStore(),
                                    agent_card=card)
    routes = (create_agent_card_routes(card)
              + create_jsonrpc_routes(handler, rpc_url="/"))
    middleware = [Middleware(RequireApiKey, key=api_key)] if api_key else []
    return Starlette(routes=routes, middleware=middleware)


def need_agents(*names: str) -> bool:
    """
    Чи відповідають агенти? Якщо ні — пояснення замість трасування стека.

    Друга найчастіша помилка: агентів не запустили, або запустили
    у вікні, яке потім закрили.
    """
    import urllib.request

    down = []
    for name in names:
        try:
            with urllib.request.urlopen(AGENTS[name] + AGENT_CARD_WELL_KNOWN_PATH,
                                        timeout=2):
                pass
        except OSError:
            down.append(name)
    if down:
        print(f"\n  [!] Не відповідають агенти: {', '.join(down)}.\n"
              "      Запустіть їх в ОКРЕМОМУ вікні терміналу — теж з активованим .venv:\n"
              "        python agents/run_all.py\n"
              "      і не закривайте це вікно, поки виконуєте роботу.\n")
    return not down


def serve(card: AgentCard, executor: AgentExecutor, port: int, *,
          api_key: str | None = None) -> None:
    """Підняти агента на порту."""
    import uvicorn

    app = build_app(card, executor, api_key=api_key)
    lock = "  (потрібен ключ)" if api_key else ""
    print(f"  {card.name}: http://{HOST}:{port}{AGENT_CARD_WELL_KNOWN_PATH}{lock}",
          flush=True)
    uvicorn.run(app, host=HOST, port=port, log_level="warning")


# ══════════════════════════════════════════════════════════════════
# Сервер: що агент робить усередині execute()
# ══════════════════════════════════════════════════════════════════
async def start_task(context: RequestContext, event_queue: EventQueue) -> TaskUpdater:
    """
    Перше, що робить агент із довгою роботою: оголосити задачу.

    Якщо це продовження (клієнт відповів на уточнення), задача вже є —
    тоді нову не створюємо, а працюємо далі з тією самою.
    """
    task = context.current_task
    if task is None:
        task = new_task_from_user_message(context.message)
        await event_queue.enqueue_event(task)
    return TaskUpdater(event_queue, task.id, task.context_id)


async def progress(updater: TaskUpdater, text: str) -> None:
    """Проміжний статус «працюю: ...» — клієнт бачить його в потоці."""
    await updater.update_status(
        TaskState.TASK_STATE_WORKING,
        new_text_message(text, task_id=updater.task_id,
                         context_id=updater.context_id))


def incoming_headers(context: RequestContext) -> dict:
    """HTTP-заголовки запиту A2A — звідси агент бере traceparent."""
    return context.call_context.state.get("headers", {}) if context.call_context else {}


async def fail_task(updater: TaskUpdater, sp, exc: Exception, public_text: str) -> None:
    """
    Задача — у стан FAILED із поясненням для того, хто питав.

    Без цього непередбачений виняток SDK віддає клієнтові як помилку
    JSON-RPC РАЗОМ із текстом винятку: перевірено — чужий агент побачив
    адресу й порт нашої моделі. Назовні — лише public_text; подробиці —
    у спан. Виняток перехоплено, тож записуємо його самі (Лекція 9).
    """
    from opentelemetry.trace import Status, StatusCode
    sp.set_status(Status(StatusCode.ERROR, str(exc)))
    sp.record_exception(exc)
    await updater.failed(new_text_message(public_text, task_id=updater.task_id,
                                          context_id=updater.context_id))


# ══════════════════════════════════════════════════════════════════
# Клієнт
# ══════════════════════════════════════════════════════════════════
@dataclass
class Reply:
    """Підсумок задачі віддаленого агента — те, що бачить той, хто питав."""
    agent: str
    state: str = ""            # COMPLETED, INPUT_REQUIRED, FAILED, CANCELED…
    text: str = ""             # текст артефактів або повідомлення
    data: list = field(default_factory=list)   # структуровані частини
    question: str = ""         # що агент перепитує (INPUT_REQUIRED)
    task_id: str = ""
    context_id: str = ""
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.state == "COMPLETED"


async def fetch_card(base_url: str, timeout: float = 10.0) -> AgentCard:
    """Картка — звичайний JSON за адресою /.well-known/agent-card.json."""
    async with httpx.AsyncClient(timeout=timeout) as http:
        r = await http.get(base_url.rstrip("/") + AGENT_CARD_WELL_KNOWN_PATH)
        r.raise_for_status()
        return ParseDict(r.json(), AgentCard(), ignore_unknown_fields=True)


def _state(value: int) -> str:
    return TaskState.Name(value).removeprefix("TASK_STATE_")


def _parts(parts, reply: Reply) -> None:
    for p in parts:
        if p.text:
            reply.text = (reply.text + "\n" + p.text).strip()
        elif p.HasField("data"):
            reply.data.append(MessageToDict(p)["data"])


def _absorb(reply: Reply, ev: StreamResponse,
            on_update: Callable[[str, str], None] | None) -> None:
    """Злити одну подію потоку в підсумок."""
    if ev.HasField("message"):             # агент відповів одразу, без задачі
        _parts(ev.message.parts, reply)
        reply.state = "COMPLETED"
        return
    if ev.HasField("task"):                # знімок задачі: стан і все, що є
        t = ev.task
        reply.task_id, reply.context_id = t.id, t.context_id
        reply.state = _state(t.status.state)
        reply.text, reply.data = "", []
        for a in t.artifacts:
            _parts(a.parts, reply)
        status = t.status
    elif ev.HasField("status_update"):
        # Продовження задачі (відповідь на уточнення) може йти БЕЗ знімка
        # задачі — лише оновленнями. Ідентифікатори є і в них.
        u = ev.status_update
        reply.task_id, reply.context_id = u.task_id, u.context_id
        reply.state = _state(u.status.state)
        status = u.status
    elif ev.HasField("artifact_update"):
        reply.task_id = ev.artifact_update.task_id or reply.task_id
        _parts(ev.artifact_update.artifact.parts, reply)
        return
    else:
        return
    note = "\n".join(p.text for p in status.message.parts if p.text)
    if reply.state == "INPUT_REQUIRED":
        reply.question = note
    elif note and on_update:
        on_update(reply.state, note)


async def ask(agent: str | AgentCard, text: str, *, task_id: str = "",
              context_id: str = "", timeout: float = DEFAULT_TIMEOUT,
              api_key: str | None = None,
              on_update: Callable[[str, str], None] | None = None) -> Reply:
    """
    Надіслати агентові повідомлення й дочекатися підсумку задачі.

    task_id і context_id — щоб продовжити ТУ САМУ задачу, наприклад
    відповісти на уточнювальне питання.

    Заголовки запиту: traceparent (одне дерево на всіх агентів) і, якщо
    треба, ключ. Таймаут — завжди явний (див. DEFAULT_TIMEOUT).
    """
    headers = otel.inject_headers()
    if api_key:
        headers[API_KEY_HEADER] = api_key
    call = ClientCallContext(service_parameters=headers, timeout=timeout)
    client = await create_client(agent, ClientConfig(streaming=True),
                                 resolver_http_kwargs={"timeout": 10})
    name = agent.name if isinstance(agent, AgentCard) else agent
    reply = Reply(agent=name)
    started = time.monotonic()
    try:
        request = SendMessageRequest(message=Message(
            role=Role.ROLE_USER, message_id=uuid.uuid4().hex,
            parts=[Part(text=text)], task_id=task_id, context_id=context_id))
        async for ev in client.send_message(request, context=call):
            _absorb(reply, ev, on_update)
    finally:
        await client.close()
    reply.seconds = time.monotonic() - started
    return reply
