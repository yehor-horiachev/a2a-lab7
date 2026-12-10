"""
compare.py — скільки коштує команда агентів: той самий запит трьома способами.

    python compare.py                  # по 3 прогони кожного способу
    python compare.py --repeat 1
    python compare.py --show reference_compare.json    # наш замір, без запуску

    команда, паралельно   оркестратор і три агенти, доручення одночасно
    команда, по черзі     те саме, доручення одне за одним
    один агент            один агент LangChain з усіма інструментами

Час міряє годинник. Токени — розподілений трейс у Phoenix: лише там
видно, скільки спалили ВСІ агенти разом. Оркестратор цього не знає:
чужі агенти непрозорі, він бачить тільки їхні відповіді.

Потрібні Phoenix (docker compose up -d) і агенти (python agents/run_all.py),
запущені ПІСЛЯ Phoenix: агент вирішує, чи писати трейси, на старті.

API-КЛЮЧІ: не потрібні.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import lab  # noqa: E402,F401 — першим: перевіряє середовище й вимикає шумні спани SDK (див. lab/__init__.py)

import orchestrator  # noqa: E402
import single  # noqa: E402
from lab import otel  # noqa: E402
from lab.a2a_kit import need_agents  # noqa: E402

# Що мусить бути у звіті, щоб він був ПОВНИМ: TEU квітня, усі три типи
# контейнерів, яких бракує, і термін до Варни. Текст повідомлення клієнту
# перевіряти кодом нема як — дивіться очима.
#
# TEU квітня шукаємо регулярним виразом, а не рядком «40 TEU»: перша версія
# вимагала саме «40 TEU» і зарахувала неповними два звіти, де модель
# написала «TEU відправлено у квітні 2026: 40». Число 40 — окремим словом,
# щоб не зарахувати «40RF» чи «40HC».
APRIL_TEU = re.compile(r"(?<![\w.])40(?![\w.,])")
MUST = (("20RF",), ("40RF",), ("40HC",),
        ("2 доб", "2 дн", "дві доби", "2-х діб", "2 діб"))


def complete(report: str) -> bool:
    return ("TEU" in report and APRIL_TEU.search(report) is not None
            and all(any(v in report for v in variants) for variants in MUST))


def fetch_spans(since: str) -> list[dict]:
    """Усі спани з Phoenix, починаючи з моменту since, — посторінково."""
    spans, cursor = [], None
    while True:
        q = {"limit": 500, "start_time": since}
        if cursor:
            q["cursor"] = cursor
        url = (f"{otel.PHOENIX_URL}/v1/projects/default/spans?"
               + urllib.parse.urlencode(q))
        with urllib.request.urlopen(url, timeout=30) as r:
            page = json.loads(r.read().decode())
        spans += page["data"]
        cursor = page.get("next_cursor")
        if not cursor:
            return spans


def cost(spans: list[dict], trace_id: str) -> tuple[int, int]:
    """Скільки викликів моделі й вихідних токенів у трейсі — по ВСІХ процесах."""
    chats = [s for s in spans if s["context"]["trace_id"] == trace_id
             and s.get("attributes", {}).get("gen_ai.operation.name") == "chat"]
    return len(chats), sum(int(s["attributes"].get("gen_ai.usage.output_tokens", 0))
                           for s in chats)


async def one(mode: str) -> dict:
    t0 = time.monotonic()
    if mode == "single":
        res = await single.run(orchestrator.DEFAULT_REQUEST)
    else:
        res = await orchestrator.run(orchestrator.DEFAULT_REQUEST,
                                     sequential=(mode == "sequential"))
    return {"mode": mode, "seconds": time.monotonic() - t0,
            "trace_id": res["trace_id"], "complete": complete(res["report"]),
            "report": res["report"]}


LABELS = {"parallel": "команда, паралельно", "sequential": "команда, по черзі",
          "single": "один агент"}


def table(runs: list[dict]) -> None:
    """Підсумок: медіана часу, викликів моделі й токенів, повнота звіту."""
    print("\n" + "=" * 78)
    print(f"  {'спосіб':<22}{'час, с (медіана)':>18}{'викликів моделі':>17}"
          f"{'вихідних токенів':>18}{'повний':>9}")
    print("-" * 78)
    for mode, label in LABELS.items():
        rs = [r for r in runs if r["mode"] == mode]
        if not rs:
            continue
        print(f"  {label:<22}{statistics.median(r['seconds'] for r in rs):>18.1f}"
              f"{statistics.median(r['llm_calls'] for r in rs):>17.0f}"
              f"{statistics.median(r['output_tokens'] for r in rs):>18.0f}"
              f"{sum(r['complete'] for r in rs):>6}/{len(rs)}")
    print("=" * 78)
    print("  Час кожного прогону: " + "; ".join(
        f"{LABELS[m]}: " + ", ".join(f"{r['seconds']:.0f}" for r in runs if r["mode"] == m)
        for m in LABELS if any(r["mode"] == m for r in runs)))


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description="Ціна команди агентів")
    ap.add_argument("--repeat", type=int, default=3)
    ap.add_argument("--json", metavar="ФАЙЛ", help="зберегти результат")
    ap.add_argument("--show", metavar="ФАЙЛ", help="лише показати збережений замір")
    args = ap.parse_args()

    if args.show:                      # наш замір — без моделі й агентів
        table(json.loads(Path(args.show).read_text(encoding="utf-8")))
        return 0

    if not otel.ollama_is_up():
        print("  [!] Ollama не відповідає на", otel.OLLAMA_URL)
        return 1
    if not need_agents(*orchestrator.TEAM):
        return 1
    if not otel.init_tracing("compare"):
        print("  [!] Phoenix не відповідає: docker compose up -d, потім перезапустіть агентів")
        return 1
    since = datetime.now(timezone.utc).isoformat()

    async def measure() -> list[dict]:
        out = []
        for i in range(args.repeat):
            for mode in ("parallel", "sequential", "single"):
                print(f"\n  ▸ прогін {i + 1}, {mode}", flush=True)
                r = await one(mode)
                print(f"    {r['seconds']:.1f} с, звіт {'повний' if r['complete'] else 'НЕПОВНИЙ'}",
                      flush=True)
                out.append(r)
        return out

    try:
        # ОДИН цикл подій на всі прогони. Модель LangChain створена при
        # імпорті й тримає HTTP-клієнт, прив'язаний до циклу, де її
        # уперше покликали. З asyncio.run на кожен прогін другий прогін
        # одиночного агента впав: «RuntimeError: Event loop is closed».
        runs = asyncio.run(measure())
    finally:
        otel.shutdown_tracing()

    print("\n  Чекаю, поки агенти дошлють спани…", flush=True)
    time.sleep(8)                      # BatchSpanProcessor шле раз на 5 с
    spans = fetch_spans(since)
    for r in runs:
        r["llm_calls"], r["output_tokens"] = cost(spans, r["trace_id"])

    table(runs)
    if args.json:
        Path(args.json).write_text(json.dumps(runs, ensure_ascii=False, indent=2),
                                   encoding="utf-8")
        print(f"\n  Збережено: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
