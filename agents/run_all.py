"""
run_all.py — підняти агентів роботи в одному вікні.

    python agents/run_all.py                       # усіх чотирьох
    python agents/run_all.py analyst warehouse     # лише цих

Кожен агент — окремий процес зі своїм портом, як і було б у житті: у
різних команд, на різних машинах. Ctrl+C зупиняє всіх.

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

# Агенти стартують тим самим Python, що й цей скрипт. Якщо вікно без
# активованого .venv — краще одне зрозуміле повідомлення тут, ніж чотири
# однакові падіння агентів.
import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

PORTS = {"analyst": 9101, "warehouse": 9102, "copywriter": 9103, "trickster": 9104}


def card_ready(port: int) -> bool:
    url = f"http://127.0.0.1:{port}/.well-known/agent-card.json"
    try:
        with urllib.request.urlopen(url, timeout=1) as r:
            return r.status == 200
    except OSError:
        return False


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    names = sys.argv[1:] or list(PORTS)
    unknown = [n for n in names if n not in PORTS]
    if unknown:
        print(f"  [!] невідомі агенти: {', '.join(unknown)}; є: {', '.join(PORTS)}")
        return 1
    busy = [n for n in names if card_ready(PORTS[n])]
    if busy:
        print(f"  [!] уже працюють: {', '.join(busy)} — спершу зупиніть їх")
        return 1

    print("  Піднімаю агентів:", flush=True)       # раніше за вивід самих агентів
    procs = {n: subprocess.Popen([sys.executable, str(HERE / f"{n}.py")])
             for n in names}
    try:
        deadline = time.monotonic() + 90      # LangChain імпортується секунди
        while time.monotonic() < deadline:
            dead = [n for n, p in procs.items() if p.poll() is not None]
            if dead:
                print(f"  [!] не піднялись: {', '.join(dead)} — див. повідомлення вище")
                return 1
            if all(card_ready(PORTS[n]) for n in names):
                break
            time.sleep(0.5)
        else:
            print("  [!] за 90 с не всі агенти відповіли")
            return 1
        print(f"\n  Готові: {', '.join(names)}. Ctrl+C — зупинити.\n", flush=True)
        while all(p.poll() is None for p in procs.values()):
            time.sleep(1)
        dead = [n for n, p in procs.items() if p.poll() is not None]
        print(f"  [!] агент зупинився: {', '.join(dead)}")
        return 1
    except KeyboardInterrupt:
        print("\n  Зупиняю агентів…")
        return 0
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.terminate()
        for p in procs.values():
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


if __name__ == "__main__":
    sys.exit(main())
