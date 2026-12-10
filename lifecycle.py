"""
lifecycle.py — життєвий цикл задачі A2A на живому агенті.

    python lifecycle.py                 # усі п'ять сценаріїв
    python lifecycle.py --scenario 2

    1  опитування   без потоку: отримати задачу одразу й питати GetTask
    2  уточнення    агент перепитує (INPUT_REQUIRED), відповідь — у ту саму задачу
    3  скасування   CancelTask посеред роботи
    4  кінець       завершену задачу не продовжиш
    5  таймаут      типовий таймаут клієнта SDK — 5 секунд

API-КЛЮЧІ: не потрібні.
"""
import argparse
import asyncio
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

from a2a.client import ClientCallContext, ClientConfig, create_client  # noqa: E402
from a2a.types.a2a_pb2 import (  # noqa: E402
    CancelTaskRequest, GetTaskRequest, Message, Part, Role, SendMessageConfiguration,
    SendMessageRequest, TaskState,
)

from lab.a2a_kit import AGENTS, ask, need_agents  # noqa: E402

SHIPMENTS = AGENTS["shipments"]


def request(text: str, **message_fields) -> SendMessageRequest:
    return SendMessageRequest(message=Message(
        role=Role.ROLE_USER, message_id=str(uuid.uuid4()),
        parts=[Part(text=text)], **message_fields))


def state(value: int) -> str:
    return TaskState.Name(value).removeprefix("TASK_STATE_")


async def scenario_poll() -> None:
    print("\n1. ОПИТУВАННЯ: returnImmediately — задача приходить одразу, далі GetTask")
    client = await create_client(SHIPMENTS, ClientConfig(streaming=False))
    req = request("Скільки відправлень було у квітні 2026 року?",)
    req.configuration.CopyFrom(SendMessageConfiguration(return_immediately=True))
    t0 = time.monotonic()
    try:
        task = None
        async for ev in client.send_message(req, context=ClientCallContext(timeout=60)):
            task = ev.task
        print(f"   {time.monotonic() - t0:5.1f} с  відповідь на SendMessage: {state(task.status.state)}")
        seen = None
        while True:
            t = await client.get_task(GetTaskRequest(id=task.id),
                                      context=ClientCallContext(timeout=30))
            note = " ".join(p.text for p in t.status.message.parts if p.text)
            if (t.status.state, note) != seen:
                print(f"   {time.monotonic() - t0:5.1f} с  GetTask: {state(t.status.state)}  {note}")
                seen = (t.status.state, note)
            # Кінцеві стани — і перервані: в INPUT_REQUIRED агент чекає на НАС,
            # опитувати далі марно — нічого не зміниться.
            if state(t.status.state) in ("COMPLETED", "FAILED", "CANCELED", "REJECTED",
                                         "INPUT_REQUIRED", "AUTH_REQUIRED"):
                break
            await asyncio.sleep(1)
        texts = [p.text for a in t.artifacts for p in a.parts if p.text]
        print(f"   результат: {texts[0] if texts else '— (артефакту немає, див. стан вище)'}")
    finally:
        await client.close()


async def scenario_clarify() -> None:
    print("\n2. УТОЧНЕННЯ: у питанні немає періоду — агент не вгадує, а перепитує")
    r = await ask(SHIPMENTS, "Скільки TEU відправлено?")
    if r.state != "INPUT_REQUIRED":
        # Перепитати чи вгадати — вирішує модель, і інколи вона вирішує
        # «за весь час». Тоді задача вже завершена, і продовжити її не можна.
        print(f"   «Скільки TEU відправлено?» -> {r.state}: {r.text}")
        print("   Цього разу модель не перепитала, а сама вибрала період.\n"
              "   Повторіть: python lifecycle.py --scenario 2")
        return
    print(f"   «Скільки TEU відправлено?» -> {r.state}: {r.question}")
    print(f"   задача {r.task_id[:8]}…, розмова {r.context_id[:8]}…")
    r2 = await ask(SHIPMENTS, "за квітень", task_id=r.task_id, context_id=r.context_id)
    print(f"   «за квітень» у ТУ САМУ задачу -> {r2.state}: {r2.text}")
    print(f"   та сама задача: {'так' if r2.task_id == r.task_id else 'ні'}")


async def scenario_cancel() -> None:
    print("\n3. СКАСУВАННЯ: CancelTask через 3 секунди після початку")
    client = await create_client(SHIPMENTS, ClientConfig(streaming=True))
    t0, task_id = time.monotonic(), None

    async def consume():
        nonlocal task_id
        async for ev in client.send_message(
                request("Який середній обсяг відправлення за березень і квітень 2026 року?"),
                context=ClientCallContext(timeout=120)):
            kind = ev.WhichOneof("payload")
            if kind == "task":
                task_id = ev.task.id
            if kind == "status_update":
                print(f"   {time.monotonic() - t0:5.1f} с  {state(ev.status_update.status.state)}")

    consumer = asyncio.create_task(consume())
    try:
        await asyncio.sleep(3)
        if task_id is None or consumer.done():
            # Агент не встиг створити задачу або, навпаки, вже все зробив.
            print("   за 3 с задача не була в роботі — скасовувати нічого.\n"
                  "   Повторіть: python lifecycle.py --scenario 3")
            return
        try:
            r = await client.cancel_task(CancelTaskRequest(id=task_id),
                                         context=ClientCallContext(timeout=30))
        except Exception as exc:                        # noqa: BLE001
            # Найімовірніше, задача завершилась між перевіркою й запитом:
            # кінцеву задачу скасувати не можна.
            print(f"   CancelTask -> {type(exc).__name__}: {exc}")
            return
        print(f"   {time.monotonic() - t0:5.1f} с  CancelTask -> {state(r.status.state)}")
        await asyncio.wait_for(consumer, 10)
        t = await client.get_task(GetTaskRequest(id=task_id),
                                  context=ClientCallContext(timeout=30))
        print(f"   стан задачі потім: {state(t.status.state)}")
    finally:
        consumer.cancel()
        await client.close()


async def scenario_terminal() -> None:
    print("\n4. КІНЕЦЬ: повідомлення в уже завершену задачу")
    r = await ask(SHIPMENTS, "Скільки TEU відправлено в березні 2026 року?")
    print(f"   перше питання -> {r.state}: {r.text or r.question}")
    if r.state != "COMPLETED":
        print("   Задача не завершилась — для цього сценарію потрібна завершена.\n"
              "   Повторіть: python lifecycle.py --scenario 4")
        return
    try:
        await ask(SHIPMENTS, "А у квітні?", task_id=r.task_id, context_id=r.context_id)
    except Exception as exc:                            # noqa: BLE001
        print(f"   «А у квітні?» у ту саму задачу -> {type(exc).__name__}: {exc}")
    print("   Нове питання — нова задача. context_id лише групує задачі однієї")
    print("   розмови; чи пам'ятає агент попередні — його внутрішня справа.")


async def scenario_timeout() -> None:
    print("\n5. ТАЙМАУТ: клієнт SDK без явного таймауту")
    client = await create_client(SHIPMENTS, ClientConfig(streaming=True))
    t0 = time.monotonic()
    try:
        async for _ in client.send_message(
                request("Який середній обсяг відправлення за березень і квітень 2026 року?")):
            pass
        print(f"   встигли за {time.monotonic() - t0:.1f} с")
    except Exception as exc:                            # noqa: BLE001
        print(f"   {type(exc).__name__} через {time.monotonic() - t0:.1f} с: {exc}")
        print("   Агент тим часом працює далі — він про таймаут клієнта не знає.")
    finally:
        await client.close()


SCENARIOS = {1: scenario_poll, 2: scenario_clarify, 3: scenario_cancel,
             4: scenario_terminal, 5: scenario_timeout}


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Життєвий цикл задачі A2A")
    ap.add_argument("--scenario", type=int, choices=sorted(SCENARIOS))
    args = ap.parse_args()
    if not need_agents("shipments"):
        return 1

    async def scenarios() -> None:          # один цикл подій на все
        for n, fn in SCENARIOS.items():
            if args.scenario in (None, n):
                await fn()

    asyncio.run(scenarios())
    return 0


if __name__ == "__main__":
    sys.exit(main())
