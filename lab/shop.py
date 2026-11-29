"""
shop.py — дані інтернет-магазину, з якими працюють агенти.

Замовлення ті самі, що в Лабораторних 5 і 6: виторг 43 600 грн,
середній чек 8 720 грн. Залишки на складі — нові, для агента «Склад».

Обидва інструменти навмисно детерміновані. Модель вирішує, ЩО
порахувати, а рахує звичайний код — так межу відповідальності видно і
в одному агенті, і в команді агентів.

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

DATA_RANGE = "дані охоплюють січень і лютий 2026 року"

ORDERS = [
    {"date": "2026-01-10", "product": "Ноутбук",    "quantity": 1, "unit_price": 25000.0},
    {"date": "2026-01-20", "product": "Навушники",  "quantity": 3, "unit_price": 1200.0},
    {"date": "2026-02-05", "product": "Кавоварка",  "quantity": 2, "unit_price": 3500.0},
    {"date": "2026-02-18", "product": "Навушники",  "quantity": 5, "unit_price": 1200.0},
    {"date": "2026-02-28", "product": "Клавіатура", "quantity": 4, "unit_price": 500.0},
]

METRICS = ("revenue", "average_check", "top_products", "orders_count")

# Залишок і поріг дозамовлення: коли лишилось стільки або менше —
# час замовляти. Навушники — лідер продажів і водночас закінчуються:
# цей висновок не бачить жоден агент окремо, лише команда.
STOCK = {
    "Ноутбук":    {"stock": 4,  "reorder_at": 2},
    "Навушники":  {"stock": 2,  "reorder_at": 5},
    "Кавоварка":  {"stock": 7,  "reorder_at": 3},
    "Клавіатура": {"stock": 15, "reorder_at": 5},
    "Мишка":      {"stock": 0,  "reorder_at": 5},
    "Монітор":    {"stock": 3,  "reorder_at": 3},
}


def _line(o: dict) -> float:
    return o["quantity"] * o["unit_price"]


def in_period(orders: list[dict], start: str | None, end: str | None) -> list[dict]:
    """Обидві межі включно. Порожня межа — без обмеження з того боку."""
    return [o for o in orders
            if (start is None or o["date"] >= start)
            and (end is None or o["date"] <= end)]


def compute_metric(plan: dict, orders: list[dict] = ORDERS) -> dict:
    """
    Порахувати метрику за планом: {"metric", "start", "end"}.

    Невідома метрика — помилка моделі, а не наша, і вона мусить бути
    видна як окремий спан зі статусом ERROR.
    """
    metric = plan.get("metric")
    if metric not in METRICS:
        raise ValueError(f"невідома метрика {metric!r}; "
                         f"очікували одну з {', '.join(METRICS)}")
    rows = in_period(orders, plan.get("start"), plan.get("end"))
    if metric == "orders_count":
        value: object = len(rows)
    elif not rows:
        value = 0
    elif metric == "revenue":
        value = sum(_line(o) for o in rows)
    elif metric == "average_check":
        value = round(sum(_line(o) for o in rows) / len(rows), 2)
    else:                                         # top_products
        sold: dict[str, int] = {}
        for o in rows:
            sold[o["product"]] = sold.get(o["product"], 0) + o["quantity"]
        value = sorted(sold.items(), key=lambda kv: kv[1], reverse=True)[:3]
    return {"metric": metric, "value": value, "orders": len(rows),
            "start": plan.get("start"), "end": plan.get("end")}


def find_product(name: str) -> str | None:
    """
    Знайти товар за назвою в будь-якій формі: «навушників», «Навушники».

    Модель передає назву так, як її відмінює. Порівнюємо перші п'ять
    літер — для шести товарів прикладу цього досить, для справжнього
    каталогу треба пошук.
    """
    stem = name.strip().lower()[:5]
    for product in STOCK:
        if product.lower()[:5] == stem:
            return product
    return None


def stock_of(name: str) -> dict:
    """Залишок одного товару."""
    product = find_product(name)
    if product is None:
        return {"product": name, "found": False,
                "known": sorted(STOCK)}
    s = STOCK[product]
    return {"product": product, "found": True, "stock": s["stock"],
            "reorder_at": s["reorder_at"],
            "low": s["stock"] <= s["reorder_at"]}


def low_stock() -> list[dict]:
    """Товари, яких лишилось не більше за поріг дозамовлення."""
    rows = [{"product": p, "stock": s["stock"], "reorder_at": s["reorder_at"]}
            for p, s in STOCK.items() if s["stock"] <= s["reorder_at"]]
    return sorted(rows, key=lambda r: r["stock"])
