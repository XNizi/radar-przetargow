"""platformazakupowa.pl - lista trwających postępowań (/all), ok. 4-5 tys. pozycji.

Lista jest posortowana po terminie, a nie po dacie publikacji, więc codziennie
przechodzimy całą i zapisujemy nowe ID transakcji.
"""
import re
from datetime import datetime

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get

BASE = "https://platformazakupowa.pl"
LIST = BASE + "/all"
_ID = re.compile(r"/transakcja/(\d+)")


def parse_list(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for row in soup.select("div.auction-row"):
        a = row.select_one("a.auction-title") or row.find("a", href=_ID)
        if not a:
            continue
        m = _ID.search(a.get("href", ""))
        if not m:
            continue
        tid = m.group(1)
        title = re.sub(r"\s*\(ID \d+\)\s*$", "", " ".join(a.get_text(" ").split()))
        info = row.select_one(".product-info")
        buyer = None
        if info:
            # nazwa zamawiającego to pierwszy "goły" tekst w .product-info (poza <b>/<span>)
            for node in info.children:
                if isinstance(node, str):
                    t = " ".join(node.split())
                    if t and not re.match(r"(Trwające|Current|Zakończone|Ended)", t):
                        buyer = t.rstrip(":")
                        break
        deadline = None
        b = row.select_one("b[title]")
        if b:
            try:
                deadline = datetime.strptime(b["title"][:19], "%d-%m-%Y %H:%M:%S").isoformat()
            except ValueError:
                pass
        out.append({"tid": tid, "title": title, "buyer": buyer, "deadline": deadline})
    return out


def _record(it: dict) -> dict:
    url = f"{BASE}/transakcja/{it['tid']}"
    return {
        "id": f"pz:{it['tid']}",
        "source": "platformazakupowa",
        "kind": classify_title(it["title"]),
        "title": it["title"],
        "buyer": it["buyer"],
        "deadline": it["deadline"],
        "url": url,
        "docs_url": url,
        "ext": {},
    }


def collect(store, log=print, max_pages: int = 80, today=None):
    """Serwis prosi roboty o długie przerwy, więc na co dzień czytamy tylko początek listy (nowe są na górze),
    a całość (przedłużone terminy) raz w tygodniu, w niedzielę."""
    from datetime import date
    if (today or date.today()).weekday() != 6:
        max_pages = min(max_pages, 10)
    new = 0
    seen_ids = set()
    for page in range(1, max_pages + 1):
        html = get(LIST, params={"page": page, "limit": 100, "query": ""}, delay=15)
        items = parse_list(html)
        fresh = [i for i in items if i["tid"] not in seen_ids]
        for it in fresh:
            seen_ids.add(it["tid"])
            if store.upsert(_record(it)):
                new += 1
        log(f"  platformazakupowa strona {page}: {len(items)}")
        if not fresh:
            break
    return new
