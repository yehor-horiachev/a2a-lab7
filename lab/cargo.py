"""
cargo.py — дані логістичного оператора «Pontos Cargo», з якими працюють агенти.

Варіант 7 «Логістика». Три джерела даних — три власники:

    SHIPMENTS   журнал відправлень (відділ продажів)   -> агент «Відправлення»
    EQUIPMENT   порожні контейнери на складі терміналу  -> агент «Склад терміналу»
    TRANSIT     нормативні терміни доставки по лініях   -> агент «Маршрути»

Еталонні числа:
    квітень — 40 TEU за 3 відправлення, березень — 56 TEU за 4;
    усього 96 TEU за 7 відправлень, середнє відправлення 13.71 TEU;
    найбільше TEU — Варна (34), Констанца (30), Пірей (24);
    бракує порожніх 20RF (0), 40RF (1), 40HC (3).

Усі інструменти детерміновані. Модель вирішує, ЩО порахувати, а рахує
звичайний код — так межу відповідальності видно і в одному агенті, і в
команді агентів.

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

DATA_RANGE = "журнал відправлень охоплює березень і квітень 2026 року"

SHIPMENTS = [
    {"date": "2026-03-04", "booking": "BK-301", "destination": "Варна",     "teu": 12},
    {"date": "2026-03-11", "booking": "BK-302", "destination": "Констанца", "teu": 20},
    {"date": "2026-03-19", "booking": "BK-303", "destination": "Стамбул",   "teu": 8},
    {"date": "2026-03-27", "booking": "BK-304", "destination": "Варна",     "teu": 16},
    {"date": "2026-04-03", "booking": "BK-305", "destination": "Пірей",     "teu": 24},
    {"date": "2026-04-15", "booking": "BK-306", "destination": "Констанца", "teu": 10},
    {"date": "2026-04-22", "booking": "BK-307", "destination": "Варна",     "teu": 6},
]

METRICS = ("teu_total", "shipments_count", "average_teu", "top_destinations")

# Порожні контейнери на складі терміналу й поріг, нижче якого їх треба
# підвезти з депо. Рефконтейнерів і 40HC бракує — а саме їх найчастіше
# бронюють на Варну: цей висновок не бачить жоден агент окремо.
EQUIPMENT = {
    "20DC":      {"stock": 14, "reorder_at": 10},
    "40DC":      {"stock": 9,  "reorder_at": 6},
    "40HC":      {"stock": 3,  "reorder_at": 8},
    "40RF":      {"stock": 1,  "reorder_at": 4},
    "20RF":      {"stock": 0,  "reorder_at": 2},
    "FLATRACK":  {"stock": 5,  "reorder_at": 2},
}

# Нормативний транзит фідерною лінією з Одеси, діб.
TRANSIT = {"Варна": 2, "Констанца": 1, "Стамбул": 2, "Пірей": 4, "Хайфа": 5}


def in_period(rows: list[dict], start: str | None, end: str | None) -> list[dict]:
    """Обидві межі включно. Порожня межа — без обмеження з того боку."""
    return [r for r in rows
            if (start is None or r["date"] >= start)
            and (end is None or r["date"] <= end)]


def compute_metric(plan: dict, rows: list[dict] = SHIPMENTS) -> dict:
    """
    Порахувати метрику відправлень за планом: {"metric", "start", "end"}.

    Невідома метрика — помилка моделі, а не наша, і вона мусить бути
    видна як окремий спан зі статусом ERROR.
    """
    metric = plan.get("metric")
    if metric not in METRICS:
        raise ValueError(f"невідома метрика {metric!r}; "
                         f"очікували одну з {', '.join(METRICS)}")
    picked = in_period(rows, plan.get("start"), plan.get("end"))
    if metric == "shipments_count":
        value: object = len(picked)
    elif not picked:
        value = 0
    elif metric == "teu_total":
        value = sum(r["teu"] for r in picked)
    elif metric == "average_teu":
        value = round(sum(r["teu"] for r in picked) / len(picked), 2)
    else:                                         # top_destinations
        by: dict[str, int] = {}
        for r in picked:
            by[r["destination"]] = by.get(r["destination"], 0) + r["teu"]
        value = sorted(by.items(), key=lambda kv: kv[1], reverse=True)[:3]
    return {"metric": metric, "value": value, "shipments": len(picked),
            "start": plan.get("start"), "end": plan.get("end")}


def find_type(name: str) -> str | None:
    """
    Знайти тип контейнера в будь-якому написанні: «40 HC», «40hc», «40-HC».

    Модель передає тип так, як прочитала його в питанні. Пробіли й
    дефіси прибираємо, регістр вирівнюємо; «флет» — це FLATRACK.
    """
    key = name.strip().upper().replace(" ", "").replace("-", "")
    if key.startswith(("FLAT", "ФЛЕТ")):
        return "FLATRACK"
    return key if key in EQUIPMENT else None


def stock_of(name: str) -> dict:
    """Скільки порожніх контейнерів одного типу стоїть на складі."""
    kind = find_type(name)
    if kind is None:
        return {"type": name, "found": False, "known": sorted(EQUIPMENT)}
    e = EQUIPMENT[kind]
    return {"type": kind, "found": True, "stock": e["stock"],
            "reorder_at": e["reorder_at"], "low": e["stock"] <= e["reorder_at"]}


def low_stock() -> list[dict]:
    """Типи контейнерів, яких лишилось не більше за поріг: що підвезти з депо."""
    rows = [{"type": t, "stock": e["stock"], "reorder_at": e["reorder_at"]}
            for t, e in EQUIPMENT.items() if e["stock"] <= e["reorder_at"]]
    return sorted(rows, key=lambda r: r["stock"])


def find_port(text: str) -> str | None:
    """Порт призначення в тексті запиту: «до Варни», «на Констанцу» -> назва з TRANSIT."""
    low = text.lower()
    for port in TRANSIT:
        if port.lower()[:4] in low:
            return port
    return None


def transit_time(port: str) -> dict:
    """Нормативний термін доставки з Одеси до порту, діб."""
    found = find_port(port)
    if found is None:
        return {"port": port, "found": False, "known": sorted(TRANSIT)}
    return {"port": found, "found": True, "transit_days": TRANSIT[found],
            "from": "Одеса"}
