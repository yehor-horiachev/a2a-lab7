"""Перерахувати «повний» у reference_compare.json виправленою compare.complete()."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compare import complete  # noqa: E402

path = Path("reference_compare.json")
runs = json.loads(path.read_text(encoding="utf-8"))
for r in runs:
    new = complete(r["report"])
    if new != r["complete"]:
        print(f"  прогін {r.get('run', '?')}, {r.get('mode', '?')}: було {r['complete']}, стало {new}")
    r["complete"] = new
path.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
