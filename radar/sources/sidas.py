"""SIDAS PZP (Madkom) - publiczna lista zamówień https://zamowienia.sidaspzp.pl/zamowienia.

Strona pobiera dane z publicznego API (to samo, co ładuje przeglądarka odwiedzającego):
  GET https://api.sidaspzp.pl/api/v2/orders?limit=100&offset=N&order=-publicationDate
  -> {"orders":[{id, orderedObject, referenceNumber, purchaser{name,city}, publicationDate,
      submissionDate, orderType, orderGrantMode, mainCpvCode, ...}], "meta":{...}}
Jedna lista dla wszystkich zamawiających. Karta: https://zamowienia.sidaspzp.pl/zamowienia/<id>.
"""
import json
from datetime import date, datetime, timedelta, timezone

from ..classify import classify_title
from ..http import get

API = "https://api.sidaspzp.pl/api/v2/orders"
PAGE = "https://zamowienia.sidaspzp.pl/zamowienia/{}"


def _iso(v):
    return v[:19] if v else None  # czas lokalny (z przesunięciem +01:00) - zostawiamy godzinę polską


def record(o: dict) -> dict:
    title = " ".join((o.get("orderedObject") or "").split()).strip("„”\"")
    p = o.get("purchaser") or {}
    return {
        "id": f"sidas:{o['id']}", "source": "sidas", "kind": classify_title(title), "title": title,
        "buyer": p.get("name"), "buyer_nip": None, "city": p.get("city"), "province": None,
        "cpv": o.get("mainCpvCode"), "published": _iso(o.get("publicationDate") or o.get("initiationDate")),
        "deadline": _iso(o.get("submissionDate")), "url": PAGE.format(o["id"]), "docs_url": PAGE.format(o["id"]),
        "ext": {"numer": o.get("referenceNumber"), "rodzaj": o.get("orderType"), "tryb": o.get("orderGrantMode")},
    }


def collect(store, log=print, days: int = 14, max_pages: int = 30):
    since = (date.today() - timedelta(days=days)).isoformat()
    today, far = date.today().isoformat(), (date.today() - timedelta(days=200)).isoformat()
    new = pages = opened = 0
    for page in range(max_pages):
        data = json.loads(get(API, params={"limit": 100, "offset": page * 100, "order": "-publicationDate"},
                              delay=2.0, timeout=60))
        rows = data.get("orders") or []
        pages += 1
        if not rows:
            break
        for o in rows:
            is_open = (o.get("submissionDate") or "")[:10] >= today
            opened += is_open
            if (is_open or (o.get("publicationDate") or o.get("initiationDate") or "9")[:10] >= since) and store.upsert(record(o)):
                new += 1
        # otwarte bywają też starsze postępowania - cofamy się o 200 dni
        if all((o.get("publicationDate") or "9")[:10] < far for o in rows):
            break
    store.save_state("sidas", {"last_run": datetime.now(timezone.utc).isoformat()[:19], "pages": pages})
    store.report("sidas", opened)
    log(f"  sidas: stron {pages}, nowych {new}")
    return new
