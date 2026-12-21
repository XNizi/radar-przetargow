"""Diagnostyka: zapisuje HTML działów zamówień, z których skaner nie odczytał żadnej pozycji."""
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .http import get


def main(data: str, n: int, out: str):
    E = {}
    for f in Path(data).glob("state/bip_generic_*z18.json"):
        E.update(json.loads(f.read_text(encoding="utf-8"))["units"])
    zero = sorted(b for b, e in E.items() if e.get("sections") and not e.get("items"))
    some = sorted(b for b, e in E.items() if e.get("items"))
    random.seed(11)
    jobs = [("zero", b) for b in random.sample(zero, n)] + [("ok", b) for b in random.sample(some, n // 4)]
    o = Path(out)
    o.mkdir(exist_ok=True)

    def one(j):
        g, b = j
        pages = []
        for s in E[b]["sections"][:4]:
            try:
                pages.append({"url": s, "html": get(s, delay=1.0, tries=2, timeout=30)})
            except Exception as e:  # noqa: BLE001
                pages.append({"url": s, "error": str(e)[:200]})
        return {"grupa": g, "bip": b, "base": E[b].get("base"), "pages": pages}

    with ThreadPoolExecutor(24) as ex, (o / "dump.jsonl").open("w", encoding="utf-8") as fh:
        for r in ex.map(one, jobs):
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
