"""
card.py — картка агента: хто я, що вмію, де мене шукати.

    python card.py                           # картки всіх агентів роботи
    python card.py http://127.0.0.1:9101     # одна картка цілком, як JSON

Картка — звичайний JSON за відомою адресою /.well-known/agent-card.json.
Щоб її прочитати, SDK не потрібен: досить HTTP GET. Саме так інший агент
дізнається, чи варто вас кликати, — ще до першого запиту.

API-КЛЮЧІ: не потрібні.
"""
import json
import sys

import requests

CARD_PATH = "/.well-known/agent-card.json"
OLD_PATH = "/.well-known/agent.json"           # так було до версії 0.3
AGENTS = {"analyst": "http://127.0.0.1:9101", "warehouse": "http://127.0.0.1:9102",
          "copywriter": "http://127.0.0.1:9103", "trickster": "http://127.0.0.1:9104"}

# Що специфікація 1.0 вимагає від картки й кожної навички.
REQUIRED = ("name", "description", "supportedInterfaces", "version",
            "capabilities", "defaultInputModes", "defaultOutputModes", "skills")
REQUIRED_SKILL = ("id", "name", "description", "tags")


def problems(card: dict) -> list[str]:
    """Чого бракує картці за специфікацією. Порожній список — усе гаразд."""
    out = [f"немає поля {f}" for f in REQUIRED if f not in card]
    for s in card.get("skills", []):
        out += [f"навичка {s.get('id', '?')}: немає {f}" for f in REQUIRED_SKILL
                if not s.get(f)]
    return out


def show(key: str, base: str) -> None:
    try:
        r = requests.get(base + CARD_PATH, timeout=3)
    except requests.RequestException:
        print(f"\n  {key}: {base} не відповідає — агент не запущений?")
        return
    card = r.json()
    print(f"\n  ▌ {card['name']}  ({key})")
    print(f"    {card['description']}")
    for i in card.get("supportedInterfaces", []):
        print(f"    інтерфейс: {i['url']}  {i['protocolBinding']}, протокол {i['protocolVersion']}")
    caps = card.get("capabilities", {})
    print(f"    стрімінг: {'так' if caps.get('streaming') else 'ні'};  "
          f"на вході {card.get('defaultInputModes')}, на виході {card.get('defaultOutputModes')}")
    for s in card.get("skills", []):
        print(f"    навичка «{s['name']}» [{', '.join(s.get('tags', []))}]")
        print(f"      {s['description']}")
        for ex in s.get("examples", []):
            print(f"      приклад: {ex}")
    if card.get("securitySchemes"):
        print(f"    автентифікація: {json.dumps(card['securitySchemes'], ensure_ascii=False)}")
    issues = problems(card)
    print("    за специфікацією 1.0: " + ("усе на місці" if not issues
                                          else "; ".join(issues)))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    if len(sys.argv) > 1:
        base = sys.argv[1].rstrip("/")
        print(json.dumps(requests.get(base + CARD_PATH, timeout=3).json(),
                         ensure_ascii=False, indent=2))
        return 0

    for key, base in AGENTS.items():
        show(key, base)

    # Пастка: більшість прикладів в інтернеті — часів 0.2, з іншою адресою.
    base = AGENTS["analyst"]
    try:
        old = requests.get(base + OLD_PATH, timeout=3).status_code
        print(f"\n  Стара адреса {OLD_PATH}: HTTP {old}. Картку шукають за {CARD_PATH}.")
    except requests.RequestException:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())

# http://<агент>/.well-known/agent-card.json