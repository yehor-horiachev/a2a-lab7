"""Спільний код Лабораторної 7: дані логістичного оператора, трасування й обв'язка A2A."""
import importlib.util
import os
import sys

# Найчастіша помилка: скрипт запустили у вікні, де НЕ активовано .venv.
# Тоді `python` — системний, пакетів роботи в ньому немає, і замість
# пояснення видно «No module named 'a2a'» десь у глибині імпортів.
# find_spec лише шукає пакет, не імпортуючи його (див. нижче, чому це важливо).
if importlib.util.find_spec("a2a") is None:
    sys.exit(
        "\n  [!] У цьому Python немає пакетів роботи (a2a-sdk):\n"
        f"      {sys.executable}\n"
        "      Активуйте середовище в КОЖНОМУ вікні терміналу, де запускаєте скрипти:\n"
        '        cd "<шлях до теки>\\a2a_lab7"\n'
        "        .venv\\Scripts\\activate          (Windows)\n"
        "        source .venv/bin/activate       (Linux/macOS)\n"
        "      Якщо теки .venv ще немає — див. «Швидкий старт» у README.md.\n")

# SDK A2A сам пише спани про власні нутрощі: кожну перевірку відповіді
# JSON-RPC, кожну подію в черзі. У трейсі нашого оркестратора їх було 33
# із 47 — дерева агентів за ними не видно. Вимикаємо, якщо не попросили
# інакше:  OTEL_INSTRUMENTATION_A2A_SDK_ENABLED=true python ...
#
# SDK читає цю змінну під час ВЛАСНОГО імпорту, тож `import lab` має
# стояти в скрипті раніше за будь-який `import a2a`.
os.environ.setdefault("OTEL_INSTRUMENTATION_A2A_SDK_ENABLED", "false")
