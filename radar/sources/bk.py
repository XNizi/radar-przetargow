"""Baza Konkurencyjności (zapytania z projektów unijnych) - publiczne API.

Wyszukiwarka zwraca wszystkie aktywne ogłoszenia (ok. 1-2 tys.), więc
codziennie przechodzimy całą listę i zapisujemy te, których jeszcze nie mamy.
"""
from ..classify import classify_title
from ..http import get_json

SEARCH = "https://bazakonkurencyjnosci.funduszeeuropejskie.gov.pl/api/announcements/search"
DETAIL_URL = "https://bazakonkurencyjnosci.funduszeeuropejskie.gov.pl/ogloszenia/{}"


def _split_place(place: str | None):
    if not place:
        return None, None
    if "," in place:
        city, prov = place.rsplit(",", 1)
        return city.strip(), prov.strip()
    return place.strip(), None


def _record(a: dict) -> dict:
    city, prov = _split_place(a.get("fulfillment_place"))
    return {
        "id": f"bk:{a['id']}",
        "source": "bk",
        "kind": classify_title(a.get("title") or ""),
        "title": (a.get("title") or "").strip(),
        "buyer": a.get("advertiser_name"),
        "city": city,
        "province": prov,
        "published": a.get("publication_date"),
        "deadline": a.get("submission_deadline"),
        "url": DETAIL_URL.format(a["id"]),
        "docs_url": DETAIL_URL.format(a["id"]),
        "ext": {"snippet": (a.get("content") or "")[:400]},
    }


def collect(store, log=print, limit: int = 100, max_pages: int = 60):
    new = 0
    total, got = None, 0
    for page in range(1, max_pages + 1):
        js = get_json(SEARCH, params={
            "page": page,
            "limit": limit,
            "sort": "default",
            "status[0]": "PUBLISHED",
        }, delay=0.8)
        data = js.get("data") or {}
        ads = data.get("advertisements") or []
        total = (data.get("meta") or {}).get("total", total)
        got += len(ads)
        for a in ads:
            if store.upsert(_record(a)):
                new += 1
        log(f"  bk strona {page}: {len(ads)} (razem {total})")
        if len(ads) < limit:
            break
    store.report("bk", got, total)
    return new
