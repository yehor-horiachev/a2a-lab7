"""
sdk.py — те саме повідомлення через клієнт a2a-sdk.

    python sdk.py

SDK сам читає картку, обирає транспорт, ставить заголовок версії і —
якщо агент уміє — вмикає потік. Замість однієї відповіді приходить
ПОСЛІДОВНІСТЬ подій: задача створена, працюю, артефакт, завершено.

API-КЛЮЧІ: не потрібні.
"""
import asyncio
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

from a2a.client import ClientCallContext, ClientConfig, create_client  # noqa: E402
from a2a.types.a2a_pb2 import Message, Part, Role, SendMessageRequest, TaskState  # noqa: E402
from google.protobuf.json_format import MessageToDict  # noqa: E402

from lab.a2a_kit import AGENTS, need_agents  # noqa: E402

BASE = AGENTS["shipments"]                    # http://127.0.0.1:9101
QUESTION = "Скільки було відправлень у березні 2026 року?"


async def main() -> None:
    client = await create_client(BASE, ClientConfig(streaming=True))
    request = SendMessageRequest(message=Message(
        role=Role.ROLE_USER, message_id=str(uuid.uuid4()),
        parts=[Part(text=QUESTION)]))
    # Таймаут явно: типовий у SDK — 5 секунд (див. lifecycle.py, сценарій 5).
    call = ClientCallContext(timeout=300)
    started = time.monotonic()
    print(f"\n  Питання: {QUESTION}\n")
    try:
        async for ev in client.send_message(request, context=call):
            t = time.monotonic() - started
            kind = ev.WhichOneof("payload")
            if kind == "task":
                print(f"  {t:5.1f} с  task           {TaskState.Name(ev.task.status.state)}")
            elif kind == "status_update":
                st = ev.status_update.status
                note = " ".join(p.text for p in st.message.parts if p.text)
                print(f"  {t:5.1f} с  status_update  {TaskState.Name(st.state)}  {note}")
            elif kind == "artifact_update":
                for p in ev.artifact_update.artifact.parts:
                    value = p.text or MessageToDict(p).get("data")
                    print(f"  {t:5.1f} с  artifact       {value}")
    finally:
        await client.close()


if __name__ == "__main__":
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if not need_agents("shipments"):
        sys.exit(1)
    asyncio.run(main())
