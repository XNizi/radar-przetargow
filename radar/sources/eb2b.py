"""eB2B (*.eb2b.com.pl) - platforma zakupowa spółek i części jednostek publicznych.

Lista otwartych postępowań (strona /open-auctions.html) pobiera dane z publicznego JSON-a,
tego samego, który ładuje przeglądarka zwykłego odwiedzającego:
  GET /auction/auction/list?page=N&start=(N-1)*limit&limit=100
  -> {"success":true,"total":..,"data":[{id,name,auction_number,company_name,region_name,
      publication_date,participation_requests_deadline,current_stage_end_time,slug,status_name,is_open,...}]}
Dane posortowane od najnowszych - idziemy stronami do momentu, aż publikacje są starsze niż okno.
Część zamawiających ma własną instancję (np. ilot.eb2b.com.pl) z tym samym API - zbieramy też z nich.
Karta postępowania: /open-preview-auction.html/<id>/<slug>.  robots.txt: brak (404).
"""
import json
import re
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from ..classify import classify_title
from ..http import get
from ..systemy import own

MAIN = "platforma.eb2b.com.pl"


def tenant(url: str) -> str | None:
    h = (urlparse(url if "://" in (url or "") else "https://" + (url or "")).hostname or "").lower()
    if not h.endswith(".eb2b.com.pl") or h.startswith("www."):
        return None
    return h


def _ts(v):
    return v.replace(" ", "T") if v else None


_DONE = re.compile(r"^\W*(zako[ńn]czon|rozstrzygni|uniewa[żz]ni|anulowan|wybran|zamkni)", re.I)
_BEFORE = re.compile(r"^\W*oczekiwanie na rozpocz", re.I)


def stage(a: dict) -> tuple[str, bool, str | None]:
    """(status, czy już zamknięte, termin ofert). Pole participation_requests_deadline bywa datą na długo po końcu
    składania ofert, dlatego przy trwającym etapie wierzymy dacie końca etapu, a zamkniętym nie dajemy terminu."""
    status = " ".join((a.get("status_name") or "").split())
    if _DONE.search(status):
        return status, True, None
    part, end = a.get("participation_requests_deadline"), a.get("current_stage_end_time")
    return status, False, (part or end) if _BEFORE.search(status) else (end or part)


def record(host: str, a: dict) -> dict:
    title = " ".join((a.get("name") or "").split())
    url = f"https://{host}/open-preview-auction.html/{a['id']}/{a.get('slug') or ''}".rstrip("/")
    status, done, dl = stage(a)
    return {
        "id": f"eb2b:{host}:{a['id']}", "source": "eb2b",
        "kind": classify_title(title), "title": title,
        "buyer": a.get("company_name"), "buyer_nip": None, "city": None,
        "province": (a.get("region_name") or "").lower() or None,
        "published": _ts(a.get("publication_date")), "deadline": _ts(dl),
        "url": url, "docs_url": url,
        "ext": {"numer": a.get("auction_number"), "status": a.get("status_name"),
                "otwarte": a.get("is_open"), "zakonczone": done, "powyzej_progu": a.get("is_value_above_limit")},
    }


def collect(store, urls: list[tuple[str, dict]], log=print, days: int = 14, max_pages: int = 80,
            budget_min: float = 60):
    t0 = time.time()
    st = store.state("eb2b")
    hosts = set(st.get("hosts", [])) | {MAIN}
    for u, _ in urls:
        h = tenant(u)
        if h:
            hosts.add(h)
    hosts |= set(own(store, "eb2b", urls))  # własne domeny z tym samym programem (przetargi.akmf.pl)
    since = (date.today() - timedelta(days=days)).isoformat()
    # otwarte postępowania miewają długie terminy - szukamy ich 120 dni wstecz
    far, today = (date.today() - timedelta(days=120)).isoformat(), date.today().isoformat()
    new, opened, skipped, errors = 0, 0, [], {}
    for h in sorted(hosts):
        if time.time() - t0 > budget_min * 60:
            log("  eb2b: koniec budżetu czasu")
            skipped = [x for x in sorted(hosts) if x >= h]
            break
        try:
            for page in range(1, max_pages + 1):
                raw = get(f"https://{h}/auction/auction/list",
                          params={"page": page, "start": (page - 1) * 100, "limit": 100}, delay=2.0, timeout=60)
                data = json.loads(raw)
                rows = data.get("data") or []
                if not data.get("success") or not rows:
                    break
                old = 0
                for a in rows:
                    pub = (a.get("publication_date") or "9")[:10]
                    old += pub < far
                    dl = (stage(a)[2] or "")[:10]
                    if a.get("is_test") or a.get("is_hidden") or (
                            pub < since and dl < today and not store.has(f"eb2b:{h}:{a['id']}")):
                        continue
                    opened += dl >= today
                    if store.upsert(record(h, a)):
                        new += 1
                if old == len(rows) or len(rows) < 100:
                    break
        except (RuntimeError, ValueError) as e:
            errors[h] = str(e)[-200:]
    st["hosts"] = sorted(hosts)
    st["errors"] = errors
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("eb2b", st)
    store.report("eb2b", opened, zrodel=len(hosts), bledy=list(errors) + skipped)
    log(f"  eb2b: {len(hosts)} instancji, nowych {new}, z błędem {len(errors)}")
    if errors and len(errors) == len(hosts):
        raise RuntimeError(f"eb2b: wszystkie instancje z błędem, np. {next(iter(errors.values()))}")
    return new
