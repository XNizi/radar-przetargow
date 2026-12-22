"""Logintrade (*.logintrade.net) - ok. 400 zamawiających, każdy na swojej subdomenie.

Publiczna lista (bez logowania), renderowana po stronie serwera:
  /rejestracja/ustawowe.html?status=aktualne        postępowania prowadzone na platformie
  /rejestracja/przetargi.html?status=aktualne       małe zapytania i postępowania poza PZP (osobna lista!)
Po 30 wierszy na stronę, dalej ?page=2, 3...
Tabela <table class="przetargi">: nazwa (link /zapytania_email,<id>,<hash>.html), znak sprawy,
data założenia, termin składania, zamawiający, status.
robots.txt blokuje tylko /zalaczniki/ i /DocumentService - z nich nie korzystamy.
Strona ma ok. 1,3 MB nawet przy kilku wierszach, więc pytamy raz dziennie i powoli.
"""
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get

LISTS = {"ustawowe": "PZP", "przetargi": "poza PZP"}
_ID = re.compile(r"/zapytania_email,(\d+),")


def tenant(url: str) -> str | None:
    h = (urlparse(url if "://" in (url or "") else "https://" + (url or "")).hostname or "").lower()
    return h if h.endswith(".logintrade.net") and h.count(".") >= 2 and not h.startswith("www.") else None


def _dt(text: str) -> str | None:
    m = re.search(r"(20\d{2}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?", text or "")
    if not m:
        return None
    return m.group(1) + (f"T{m.group(2)}:00" if m.group(2) else "")


def parse_list(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    table = soup.select_one("table.przetargi")
    if not table:
        return []
    out = []
    for tr in table.select("tbody tr"):
        a = tr.select_one("td.przetarg a[href]")
        if not a:
            continue
        m = _ID.search(a["href"])
        if not m:
            continue
        cells = [" ".join(td.get_text(" ").split()) for td in tr.select("td.data")]
        znak = tr.select_one("td.przetarg_znak")
        status = tr.select_one("td span[class*=icon-sign]")
        out.append({
            "id": m.group(1), "url": a["href"], "title": " ".join(a.get_text(" ").split()),
            "znak": " ".join(znak.get_text(" ").split()) if znak else None,
            "created": _dt(cells[0]) if len(cells) > 0 else None,
            "deadline": _dt(cells[1]) if len(cells) > 1 else None,
            "buyer": cells[2] if len(cells) > 2 else None,
            "active": bool(status and "active" in (status.get("class") or [])),
        })
    return out


def collect(store, urls: list[tuple[str, dict]], log=print, budget_min: float = 110):
    """urls: [(adres zamawiającego na platformie, dane zamawiającego)]."""
    t0 = time.time()
    st = store.state("logintrade")
    tenants = st.setdefault("tenants", {})
    for url, b in urls:
        h = tenant(url)
        if h and h not in tenants:
            tenants[h] = {"buyer": b.get("name"), "nip": b.get("key")}
    todo = sorted(tenants)
    cursor = st.get("cursor", 0) % max(1, len(todo))
    order = todo[cursor:] + todo[:cursor]
    new = done = errors = opened = 0
    failed = []
    for t in tenants.values():  # 404 bywa chwilowe - raz w tygodniu sprawdzamy listy od nowa
        if datetime.now(timezone.utc).weekday() == 6:
            t.pop("no_lists", None)
    log(f"  logintrade: {len(todo)} zamawiających, start od #{cursor}")
    for h in order:
        if time.time() - t0 > budget_min * 60:
            log("  logintrade: koniec budżetu czasu, dokończę w następnym przebiegu")
            break
        done += 1
        cur = tenants[h]
        try:
            for kind, label in LISTS.items():
                if kind in cur.get("no_lists", []):
                    continue
                rows, ids = [], set()
                try:
                    for page in range(1, 21):
                        html = get(f"https://{h}/rejestracja/{kind}.html",
                                   params={"status": "aktualne", **({"page": page} if page > 1 else {})}, delay=1.5, timeout=60)
                        part = [r for r in parse_list(html) if r["id"] not in ids]
                        ids |= {r["id"] for r in part}
                        rows += part
                        if len(part) < 30:
                            break
                except RuntimeError as e:
                    if "HTTP 404" in str(e):
                        cur.setdefault("no_lists", []).append(kind)
                        continue
                    raise
                opened += len(rows)
                for r in rows:
                    if store.upsert({
                        "id": f"lt:{h}:{r['id']}", "source": "logintrade",
                        "kind": classify_title(r["title"]), "title": r["title"],
                        "buyer": r["buyer"] or cur.get("buyer"), "buyer_nip": cur.get("nip"),
                        "published": r["created"], "deadline": r["deadline"],
                        "url": r["url"], "docs_url": r["url"],
                        "ext": {"lista": label, "numer": r["znak"], "aktywne": r["active"]},
                    }):
                        new += 1
            cur.pop("error", None)
        except RuntimeError as e:
            cur["error"] = str(e)[-200:]
            errors += 1
            failed.append(h)
    st["cursor"] = (cursor + done) % max(1, len(todo))
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("logintrade", st)
    store.report("logintrade", opened, zrodel=len(todo), bledy=failed + order[done:])
    log(f"  logintrade: sprawdzono {done}, nowych {new}, z błędem {errors}")
    return new
