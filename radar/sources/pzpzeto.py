"""PZP - "Platforma Zamówień Publicznych" (ZETO), ok. 65 urzędów, każdy pod własnym adresem (np. zamowienia.olsztyn.eu).

Strona pobiera publiczną listę bez logowania (to samo, co widzi odwiedzający):
  POST https://<adres>/api/Offers  {"orderBy":"1","pageNumber":0,...}  -> {pagesCount, items:[...]} po kilka na stronę,
od najnowszych. Karta: https://<adres>/#/offer/<uuid>. Obejmuje też małe zapytania. Godziny w czasie polskim.
"""
import time
from datetime import date, datetime, timedelta, timezone

from ..classify import classify_title
from ..http import post_json
from ..systemy import hosts

BODY = {"orderTypeIds": [], "publicProcurementTypes": [], "CPVcodes": [], "orderBy": "1", "offerStatuses": []}


def _ts(v):
    return v[:19] if v and not v.startswith("0001") else None


def record(host: str, o: dict) -> dict:
    title = " ".join((o.get("name") or "").split())
    url = f"https://{host}/#/offer/{o['uuid']}"
    cpv = ",".join(f"{c['code']} ({c.get('description') or ''})" for c in o.get("cpvCodes") or [] if c.get("code"))
    return {
        "id": f"pzp:{host}:{o['uuid']}", "source": "pzp", "kind": classify_title(title), "title": title,
        "buyer": o.get("unitName"), "buyer_nip": None, "city": None, "province": None, "cpv": cpv or None,
        "published": _ts(o.get("publicationDate")), "deadline": _ts(o.get("offersDate")), "url": url, "docs_url": url,
        "ext": {"numer": o.get("number"), "tryb": o.get("orderType"), "rodzaj": o.get("publicProcurementType")},
    }


def collect(store, log=print, days: int = 30, max_pages: int = 25, budget_min: float = 25):
    t0, new, opened, errors = time.time(), 0, 0, {}
    since, today = (date.today() - timedelta(days=days)).isoformat(), date.today().isoformat()
    hs = hosts(store, "pzp")
    for h in hs:
        if time.time() - t0 > budget_min * 60:
            log("  pzp: koniec budżetu czasu")
            break
        try:
            for page in range(max_pages):
                data = post_json(f"https://{h}/api/Offers", {**BODY, "pageNumber": page}, delay=1.0, timeout=60)
                items = data.get("items") or []
                stale = 0
                for o in items:
                    opened += (o.get("offersDate") or "")[:10] >= today
                    if (o.get("publicationDate") or "9")[:10] < since and (o.get("offersDate") or "")[:10] < today:
                        stale += 1
                        continue
                    new += bool(store.upsert(record(h, o)))
                if not items or stale == len(items) or page + 1 >= (data.get("pagesCount") or 1):
                    break
        except (RuntimeError, KeyError, TypeError) as e:
            errors[h] = str(e)[-160:]
    store.save_state("pzp", {"last_run": datetime.now(timezone.utc).isoformat()[:19], "adresow": len(hs), "errors": errors})
    store.report("pzp", opened, zrodel=len(hs), bledy=list(errors))
    log(f"  pzp: {len(hs)} zamawiających, nowych {new}, z błędem {len(errors)}")
    if hs and len(errors) == len(hs):
        raise RuntimeError(f"pzp: wszystkie adresy z błędem, np. {next(iter(errors.values()))}")
    return new
