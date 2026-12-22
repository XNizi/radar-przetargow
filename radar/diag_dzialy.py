"""Dokąd naprawdę prowadzą zapisane adresy działów zamówień (pierwszy dział każdej strony)."""
import collections
import json
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .http import get
from .sources import generic as g

_ZAM = re.compile(r"zam[óo]wieni|przetarg|zapytani\w* (ofert|cen)|post[ęe]powani", re.I)


def one(j):
    grp, base, s, items = j
    r = {"grupa": grp, "dzial": s, "base": base}
    try:
        html, final = get(s, delay=1.0, tries=2, timeout=25, with_url=True)
    except RuntimeError as e:
        r["wynik"] = "nie otwiera sie"
        r["info"] = str(e)[-70:]
        if "HTTP 4" in str(e) or "HTTP 5" in str(e):
            p = urlparse(s)  # czy winne jest obcięcie końcowego ukośnika
            alt = f"{p.scheme}://{p.netloc}{p.path.rstrip('/')}/" + (f"?{p.query}" if p.query else "")
            try:
                get(alt, delay=1.0, tries=1, timeout=25)
                r["wynik"] = "psuje go obciety ukosnik"
            except RuntimeError:
                pass
        return r
    soup = BeautifulSoup(html, "lxml")
    title = " ".join((soup.title.get_text(" ") if soup.title else "").split())[:80]
    h = " | ".join(" ".join(x.get_text(" ").split())[:60] for x in soup.find_all(["h1", "h2"])[:4])
    g._strip_layout(soup)
    body = " ".join(soup.get_text(" ").split())
    links = [(" ".join(a.get_text(" ").split()), a["href"]) for a in soup.find_all("a", href=True)]
    r.update(final=final, tytul=title, naglowki=h, tresc=len(body), linkow=len(links),
             link_zam=[t[:70] for t, _ in links if _ZAM.search(t)][:5], tekst=body[:260])
    it = g.extract_items(html, s, set())
    r["pozycje"] = [i["title"][:70] for i in it[:4]]
    r["n"] = len(it)
    r["lata"] = sorted(set(re.findall(r"20[12]\d", body)))[-2:]
    if g.canon(final) == g.canon(base or "") or urlparse(final).path in ("", "/") and not urlparse(final).query:
        r["wynik"] = "przekierowanie na strone glowna"
    elif len(body) < 250:
        r["wynik"] = "prawie pusta strona"
    elif not _ZAM.search(title + " " + h + " " + body[:1500]):
        r["wynik"] = "nie o zamowieniach"
    elif not it:
        r["wynik"] = "o zamowieniach, bez ogloszen"
    else:
        r["wynik"] = "sa pozycje"
    return r


def main(data: str, n: int, out: str):
    E = {}
    for f in Path(data).glob("state/bip_generic_*z18.json"):
        E.update(json.loads(f.read_text(encoding="utf-8"))["units"])
    P = {"czyta": [], "pusto": []}
    for e in E.values():
        if e.get("sections"):
            P["czyta" if e.get("items") else "pusto"].append(("czyta" if e.get("items") else "pusto", e.get("base"), e["sections"][0], e.get("items")))
    random.seed(12)
    jobs = [j for k in P for j in random.sample(sorted(P[k], key=lambda x: x[2]), n)]
    with ThreadPoolExecutor(50) as ex:
        R = list(ex.map(one, jobs))
    for k in P:
        print("GRUPA", k, len(P[k]), dict(collections.Counter(r["wynik"] for r in R if r["grupa"] == k).most_common()))
    o = Path(out)
    o.mkdir(exist_ok=True)
    (o / "dump.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in R), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
