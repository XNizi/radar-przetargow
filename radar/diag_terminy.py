"""Sprawdzian terminów: ogłoszenia z BIP-ów połączone z BZP, więc prawdziwy termin jest znany."""
import collections
import gzip
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .terminy import from_page


def main(data: str, n: int):
    J = []
    with gzip.open(Path(data) / "views" / "przetargi.jsonl.gz", "rt", encoding="utf-8") as fh:
        for line in fh:
            t = json.loads(line)
            z = t["zrodla"]
            if not any(x["source"] == "bzp" for x in z) or not (t.get("deadline") or "") > "2026-11-15":
                continue
            for x in z:
                if x["source"] == "bip-www" and "#t" not in x["url"]:
                    J.append((x["url"], t["deadline"], t.get("published"), t["title"][:60]))
    random.seed(3)
    J = random.sample(J, min(n, len(J)))

    def one(j):
        try:
            return (*from_page(j[0], j[2] and j[2][:10]), "")
        except Exception as e:  # noqa: BLE001
            return None, "blad", str(e)[:100]
    with ThreadPoolExecutor(30) as ex:
        R = list(ex.map(one, J))
    c = collections.Counter()
    for (u, dl, pub, t), (d, src, err) in zip(J, R):
        k = "blad strony" if src == "blad" else "brak" if not d else "dobry dzien" if d[:10] == dl[:10] else "ZLY"
        c[k] += 1
        c["zrodlo " + src] += 1
        if k == "dobry dzien" and len(d) > 10:
            c["godzina " + ("dobra" if d[11:16] == dl[11:16] else "ZLA")] += 1
        if k in ("ZLY", "brak"):
            print(k, "|", u[:130], "| BZP", dl[:16], "| my", d, "|", t)
    print("próba", len(J), dict(c))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]))
