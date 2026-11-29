"""
raw.py — повідомлення агентові «руками»: JSON-RPC 2.0 через requests.

    python raw.py

Без SDK видно, що A2A — це звичайний HTTP: POST на адресу з картки,
тіло — JSON-RPC, метод SendMessage. Три запити:

    1. правильний: метод SendMessage і заголовок A2A-Version: 1.0
    2. той самий, але БЕЗ заголовка версії
    3. старий метод message/send — як у більшості прикладів 2025 року

API-КЛЮЧІ: не потрібні.
"""
import json
import sys
import uuid

import requests

URL = "http://127.0.0.1:9101/"          # з картки: supportedInterfaces[0].url
QUESTION = "Який середній чек за січень і лютий 2026 року?"


def rpc(method: str, params: dict, headers: dict) -> dict:
    body = {"jsonrpc": "2.0", "id": str(uuid.uuid4()), "method": method,
            "params": params}
    return requests.post(URL, json=body, headers=headers, timeout=300).json()


def message(text: str) -> dict:
    """Повідомлення A2A 1.0: роль, ідентифікатор, частини."""
    return {"role": "ROLE_USER", "messageId": str(uuid.uuid4()),
            "parts": [{"text": text}]}


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    params = {"message": message(QUESTION)}
    print("\n1. SendMessage, заголовок A2A-Version: 1.0. Тіло запиту:")
    print(json.dumps({"jsonrpc": "2.0", "id": "…", "method": "SendMessage",
                      "params": params}, ensure_ascii=False, indent=2))
    print("\n   Чекаємо: за замовчуванням виклик блокуючий — відповідь прийде,")
    print("   коли задача завершиться.\n")
    try:
        res = rpc("SendMessage", params, {"A2A-Version": "1.0"})
    except requests.ConnectionError:
        print(f"  [!] {URL} не відповідає. Запустіть агентів в ОКРЕМОМУ вікні\n"
              "      (теж з активованим .venv):  python agents/run_all.py")
        return 1
    if "error" in res:        # JSON-RPC: помилка приходить у тілі, з HTTP 200
        print(f"   помилка {res['error'].get('code')}: {res['error'].get('message')}")
        return 1
    task = res["result"]["task"]
    print(f"   задача {task['id']}")
    print(f"   розмова (contextId) {task['contextId']}")
    print(f"   стан: {task['status']['state']}")
    for a in task.get("artifacts", []):
        for p in a["parts"]:
            kind = "текст" if "text" in p else "дані"
            value = p.get("text") or json.dumps(p.get("data"), ensure_ascii=False)
            print(f"   артефакт «{a.get('name', '')}», частина-{kind}: {value}")
    print(f"   історія: {len(task.get('history', []))} повідомл.")

    print("\n2. Той самий запит БЕЗ заголовка A2A-Version:")
    err = rpc("SendMessage", {"message": message(QUESTION)}, {}).get("error", {})
    print(f"   помилка {err.get('code')}: {err.get('message')}")

    print("\n3. Старий метод message/send (протокол 0.3):")
    old = {"message": {"role": "user", "kind": "message", "messageId": str(uuid.uuid4()),
                       "parts": [{"kind": "text", "text": QUESTION}]}}
    err = rpc("message/send", old, {"A2A-Version": "1.0"}).get("error", {})
    print(f"   помилка {err.get('code')}: {err.get('message')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
