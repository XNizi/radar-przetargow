"""ProEbiz "Josephine" (josephine.proebiz.com) - publiczna lista przetargów, wiersz = jedno postępowanie.

/pl/public-tenders/all?filter[nuts]=167 (PL), HTML renderowany po stronie serwera, robots.txt dopuszcza.
Tabela table-rowlink: id | znak + nr BZP | tytuł + CPV | ... | zamawiający + kraj | próg | termin + status | link.
Paginacja nieznana: idziemy po linkach z "page=" i zatrzymujemy się, gdy strona nie wnosi nowych wierszy.
"""
import re
from datetime import datetime, timezone
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get

BASE = "https://josephine.proebiz.com"
# tylko trwające postępowania z Polski; kolejne strony: /pl/public-tenders/all/<N>?...
LIST_URL = BASE + "/pl/public-tenders/all?filter%5Bnuts%5D=167&filter%5Bstate%5D=executed"
PAGE_URL = BASE + "/pl/public-tenders/all/{n}?filter%5Bnuts%5D=167&filter%5Bstate%5D=executed"
_DT = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}):(\d{2})(?::(\d{2}))?)?")
_BZP = re.compile(r"\d{4}/BZP\s*\d+/\d+")


def _txt(el) -> str:
    return " ".join(el.get_text(" ").split()) if el else ""


def _parts(td):
    """(tekst pogrubiony, tekst po <br>) komórki."""
    strong = td.find("strong")
    first = _txt(strong)
    rest = _txt(td)
    if first and rest.startswith(first):
        rest = rest[len(first):].strip()
    return first, rest


def _dt(text: str) -> str | None:
    m = _DT.search(text or "")
    if not m:
        return None
    d, mo, y, h, mi, s = m.groups()
    return f"{y}-{mo}-{d}T{h or '00'}:{mi or '00'}:{s or '00'}"


def parse_list(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    for tr in soup.select("table.table-rowlink tbody tr"):
        tds = tr.find_all("td", recursive=False)
        if len(tds) < 7:
            continue
        tid = _txt(tds[0])
        if not tid.isdigit():
            continue
        a = tr.select_one("td.rowlink-skip a[href*='/tender/']") or tr.select_one("a[href*='/tender/']")
        url = urljoin(BASE, a["href"]) if a else f"{BASE}/pl/tender/{tid}/summary"
        znak, bzp_t = _parts(tds[1])
        title, cpv = _parts(tds[2])
        buyer, country = _parts(tds[4])
        _, prog = _parts(tds[5])
        dl_td = tds[6]
        _, status = _parts(dl_td)
        bzp = _BZP.search(bzp_t)
        out.append({
            "id": tid, "znak": znak or None, "bzp": bzp.group(0) if bzp else None,
            "title": title, "cpv": cpv or None, "buyer": buyer or None, "country": country,
            "prog": prog or None, "deadline": _dt(_txt(dl_td)), "status": status or None, "url": url,
        })
    return out


def _next_pages(html: str, current: str) -> list[str]:
    soup = BeautifulSoup(html, "lxml")
    urls = []
    for a in soup.select("a[href*='page='], .pagination a[href*='/public-tenders/all/']"):
        u = urljoin(current, a["href"].replace("&amp;", "&"))
        if u not in urls and u != current:
            urls.append(u)
    return urls


def collect(store, log=print, max_pages: int = 400):
    seen_rows: set[str] = set()
    complete = False
    # strony po kolei (1, 2, 3...) - stronicowanie pokazuje tylko kilka numerów naraz
    queue = [LIST_URL] + [PAGE_URL.format(n=n) for n in range(2, max_pages + 1)]
    seen_urls = set(queue)
    new = pages = 0
    while queue and pages < max_pages:
        url = queue.pop(0)
        try:
            html = get(url, delay=2.0, timeout=60)
        except RuntimeError as e:
            log(f"  josephine: {e}")
            break
        pages += 1
        rows = parse_list(html)
        fresh = [r for r in rows if r["id"] not in seen_rows]
        if not fresh:
            complete = True  # doszliśmy do pustej strony, czyli do końca listy
            break
        for r in fresh:
            seen_rows.add(r["id"])
            if r["country"] and r["country"].strip().upper() != "PL":
                continue
            if store.upsert({
                "id": f"jos:{r['id']}", "source": "josephine",
                "kind": classify_title(r["title"]), "title": r["title"],
                "buyer": r["buyer"], "buyer_nip": None, "city": None, "province": None,
                "cpv": r["cpv"], "published": None, "deadline": r["deadline"],
                "url": r["url"], "docs_url": r["url"],
                "ext": {"znak": r["znak"], "bzp": r["bzp"], "prog": r["prog"], "status": r["status"]},
            }):
                new += 1
        for u in _next_pages(html, url):
            if u not in seen_urls:
                seen_urls.add(u)
                queue.append(u)
    st = store.state("josephine")
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    st["pages"] = pages
    store.report("josephine", len(seen_rows), do_konca=complete)
    store.save_state("josephine", st)
    log(f"  josephine: stron {pages}, wierszy {len(seen_rows)}, nowych {new}")
    return new
