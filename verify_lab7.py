"""
verify_lab7.py — швидка перевірка, що все готово до роботи.

Виконується за секунди і НЕ викликає модель: перевіряє Python і
пакети (і чи активовано .venv), Ollama й модель, Docker і Phoenix,
порти агентів, а також три пастки, на яких найчастіше губиться час.
Запускайте першою.

    python verify_lab7.py

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

PORTS = {9101: "Аналітик продажів", 9102: "Склад", 9103: "Копірайтер",
         9104: "Ціни конкурентів"}


def _colour() -> bool:
    """
    Кольори лише там, де термінал їх розуміє. Класичний conhost на
    Windows замість зеленого «ok» показав би «←[32mok ←[0m».
    """
    if os.environ.get("NO_COLOR") or not sys.stdout.isatty():
        return False
    if os.name != "nt":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        return bool(k.GetConsoleMode(h, ctypes.byref(mode))
                    and k.SetConsoleMode(h, mode.value | 0x0004))
    except Exception:                                   # noqa: BLE001
        return False


GREEN, RED, YELLOW, DIM, OFF = (("\033[32m", "\033[31m", "\033[33m", "\033[90m", "\033[0m")
                                if _colour() else ("", "", "", "", ""))


class Check:
    def __init__(self):
        self.bad: list[str] = []

    def __call__(self, ok: bool, title: str, hint: str = "") -> bool:
        print(f"  {GREEN + 'ok ' + OFF if ok else RED + 'НІ ' + OFF} {title}")
        if hint and not ok:
            print(f"       {DIM}{hint}{OFF}")
        if not ok:
            self.bad.append(title)
        return ok

    def warn(self, title: str, hint: str = "") -> None:
        print(f"  {YELLOW}!  {OFF} {title}")
        if hint:
            print(f"       {DIM}{hint}{OFF}")


def get_json(url: str, timeout: float = 2):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return json.loads(r.read().decode())


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    print("=" * 66)
    print("  ПЕРЕВІРКА ЛАБОРАТОРНОЇ 7")
    print("=" * 66)
    c = Check()

    # ── Python і пакети ─────────────────────────────────────────────
    print("\n── Python і пакети ──")
    v = sys.version_info
    c(v >= (3, 10), f"Python {v.major}.{v.minor}.{v.micro}", "потрібен 3.10+")
    # Найчастіша помилка — вікно без активованого .venv: тоді `python`
    # системний, і пакетів роботи в ньому немає, хоч ви їх і ставили.
    in_venv = sys.prefix != sys.base_prefix
    c(in_venv, "Python із віртуального середовища",
      f"зараз: {sys.executable}\n"
      "       .venv\\Scripts\\activate  — у КОЖНОМУ вікні терміналу, де запускаєте скрипти")
    for pkg in ("a2a-sdk", "uvicorn", "httpx", "langchain", "langgraph",
                "langchain-ollama", "opentelemetry-sdk", "requests"):
        try:
            c(True, f"{pkg} {metadata.version(pkg)}")
        except metadata.PackageNotFoundError:
            c(False, pkg, "pip install -r requirements.txt" if in_venv
              else "спершу активуйте .venv, потім перевірте знову")
    if c.bad:
        print("\n  Без пакетів далі перевіряти нічого.")
        return 1

    import lab                                            # noqa: F401 — раніше за a2a
    from a2a.utils.constants import AGENT_CARD_WELL_KNOWN_PATH, PROTOCOL_VERSION_CURRENT

    from lab import a2a_kit, otel

    # Версія ПРОТОКОЛУ — не те саме, що версія пакета: a2a-sdk 1.3.1
    # говорить протоколом A2A 1.0. Приклади для 0.2–0.3 з ним не працюють.
    c(PROTOCOL_VERSION_CURRENT == "1.0",
      f"протокол A2A {PROTOCOL_VERSION_CURRENT}, картка — {AGENT_CARD_WELL_KNOWN_PATH}")

    # ── сервіси ─────────────────────────────────────────────────────
    print("\n── сервіси ──")
    c(otel.ollama_is_up(), f"Ollama відповідає на {otel.OLLAMA_URL}",
      "запустіть Ollama: https://ollama.com")
    if otel.ollama_is_up():
        c(otel.model_is_pulled(otel.MODEL), f"модель {otel.MODEL} завантажена",
          f"ollama pull {otel.MODEL}")
    docker = shutil.which("docker")
    running = False
    if docker:
        p = subprocess.run([docker, "ps", "--format", "{{.Names}}"],
                           capture_output=True, text=True)
        running = p.returncode == 0
    c(bool(docker) and running, "Docker запущений",
      "запустіть Docker Desktop" if docker else "встановіть Docker Desktop")
    c(otel.phoenix_is_up(), f"Phoenix відповідає на {otel.PHOENIX_URL}",
      "docker compose up -d  (з кореня репозиторію), ПОТІМ агентів")

    # ── порти агентів: вільні або вже наші ──────────────────────────
    print("\n── порти агентів ──")
    for port, name in PORTS.items():
        url = f"http://127.0.0.1:{port}{AGENT_CARD_WELL_KNOWN_PATH}"
        try:
            card = get_json(url, timeout=1)
        except (urllib.error.URLError, OSError, ValueError):
            c(True, f"{port} вільний — тут житиме «{name}»")
            continue
        c(card.get("name") == name,
          f"{port}: «{card.get('name', '?')}» уже працює",
          "порт зайнятий чужою програмою — зупиніть її або змініть порт агента")

    # ── пастки ──────────────────────────────────────────────────────
    print("\n── три пастки ──")
    c(a2a_kit.DEFAULT_TIMEOUT > 5,
      f"таймаут клієнта явний: {a2a_kit.DEFAULT_TIMEOUT:.0f} с",
      "типовий таймаут клієнта SDK — 5 с; агент із моделлю думає довше")
    c(os.environ.get("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED") == "false",
      "власні спани SDK вимкнено",
      "інакше в трейсі 33 спани з 47 — нутрощі SDK; import lab — першим")
    c(otel.NUM_CTX <= 16384, f"контекст моделі обмежено: num_ctx = {otel.NUM_CTX}",
      "без обмеження qwen3:4b бере 131 072 токени й з'їжджає на процесор")

    # ── файли ───────────────────────────────────────────────────────
    print("\n── файли ──")
    for rel in ("lab/a2a_kit.py", "lab/otel.py", "lab/lc_otel.py", "lab/shop.py",
                "agents/analyst.py", "agents/warehouse.py", "agents/copywriter.py",
                "agents/trickster.py", "agents/run_all.py", "orchestrator.py",
                "compare.py", "trust.py", "docker-compose.yml"):
        c((ROOT / rel).exists(), rel)

    print("\n" + "=" * 66)
    if c.bad:
        print(f"  ПРОБЛЕМ: {len(c.bad)}")
        for b in c.bad:
            print(f"    · {b}")
        print("=" * 66)
        return 1
    print("  Усе на місці. Далі — у ДРУГОМУ вікні, теж з активованим .venv:")
    print("    python agents/run_all.py   — підняти агентів, вікно лишиться зайнятим")
    print("  а в цьому:")
    print("    python card.py             — картки агентів")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
