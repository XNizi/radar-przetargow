"""Skuteczność BIP-ów na AKTUALNYM kodzie (nie na stanie bazy).

Bierze przetargi z BZP z ostatnich dni i strony ich zamawiających, na żywo szuka działów i czyta ogłoszenia tak jak
nocny skaner, a potem sprawdza, czy ten przetarg jest wśród odczytanych. Gdy nie ma - przechodzi stronę ręcznie
(diag_bip.check), żeby odróżnić "wisi, a my go gubimy" od "nie ma go tam wcale".
Skuteczność = złapane / (złapane + wiszące, a zgubione).
"""
import collections
import json
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .coverage import _norm, same_title
from .diag_bip import _key, check
from .diag_linki import ai_ok
from .sources import generic as g
from .sources.samorzad import is_govpl
from .sources.ssdip import is_ssdip
from .store import Store
from .units import all_units


def one(j: dict) -> dict:
    try:
        secs, nav, _ = g.find_sections(j["bip"])
    except Exception as e:  # noqa: BLE001
        return {**j, "wynik": "blad", "blad": str(e)[:120]}
    k, n, pages = _key(j["title"]), 0, {}
    for s in secs:
        try:
            html = g._get_page(s)[0]
        except RuntimeError:
            continue
        items = g.extract_items(html, s, nav)
        n += len(items)
        for i in items:
            if same_title(j["title"], i["title"]) or (len(k) > 20 and k in _norm(i["title"])):
                return {**j, "wynik": "zlapany", "gdzie": s}
        pages[s] = html
    r = check({**j, "sections": secs})
    r.update(sections=secs, odczytanych=n)
    if r["wynik"] in ("parser", "dzial") and ai_ok(j["bip"]):
        # kawałek strony wokół tytułu - do poprawiania odczytu
        try:
            html = pages.get(r["gdzie"]) or g._get_page(r["gdzie"])[0]
            soup = BeautifulSoup(html, "lxml")
            hit = [e for e in soup.find_all(True) if k[:35] in _norm(e.get_text(" "))]
            if hit:
                e = hit[-1]
                r["html"] = re.sub(r"\s+", " ", str(e.find_parent(["li", "tr", "article", "div", "table"]) or e))[:1500]
        except RuntimeError:
            pass
    return r


def main(data: str, n: int, out: str):
    s = Store(data)
    units = all_units(s)
    g.KNOWN.update(g.canon(b) for b in (g.clean_url(u.get("bip")) for u in units) if b)
    g.KNOWN_HOSTS.update(re.split(r"[/?]", k)[0] for k in g.KNOWN)
    by_nip = collections.defaultdict(list)
    for u in units:
        nip = re.sub(r"\D", "", str(u.get("nip") or ""))
        b = g.clean_url(u.get("bip"))
        if len(nip) == 10 and b and not is_govpl(b) and not is_ssdip(b) and not g.OWN_SOURCES.search(urlparse(b).hostname):
            by_nip[nip].append(b)
    since = (date.today() - timedelta(days=10)).isoformat()
    jobs = {}
    for _, r in s._index.values():
        if r["source"] == "bzp" and (r.get("ext") or {}).get("noticeType") == "ContractNotice" \
                and (r.get("published") or "")[:10] >= since and len(_key(r["title"])) >= 25:
            for b in by_nip.get(re.sub(r"\D", "", str(r.get("buyer_nip") or "")), [])[:1]:
                jobs.setdefault(b, {"title": r["title"][:200], "buyer": r["buyer"], "bip": b})
    random.seed(5)
    todo = random.sample(sorted(jobs.values(), key=lambda x: x["bip"]), min(n, len(jobs)))
    print("kandydatów", len(jobs), "sprawdzam", len(todo))
    with ThreadPoolExecutor(40) as ex:
        R = list(ex.map(one, todo))
    c = collections.Counter(r["wynik"] for r in R)
    lost = c["parser"] + c["dzial"]
    print("WYNIK:", dict(c))
    print(f"SKUTECZNOŚĆ: {c['zlapany']}/{c['zlapany'] + lost} = {100 * c['zlapany'] / max(1, c['zlapany'] + lost):.0f}%")
    for r in R:
        if r["wynik"] in ("parser", "dzial"):
            print(r["wynik"], "|", r["title"][:70], "|", r["bip"], "|", r.get("gdzie"), "| odczytanych", r.get("odczytanych"))
    o = Path(out)
    o.mkdir(exist_ok=True)
    with (o / "dump.jsonl").open("w", encoding="utf-8") as fh:
        for r in R:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
