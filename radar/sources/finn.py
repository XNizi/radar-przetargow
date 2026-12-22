"""FINN e-Zamówienia Publiczne (*.e-zp.finn.pl) - każdy zamawiający na swojej subdomenie.

Lista postępowań to aplikacja, która pobiera dane z publicznego GraphQL (bez logowania):
  POST https://<zamawiajacy>.e-zp.finn.pl/graphql  operationName=procurements
Obejmuje też zamówienia, do których nie stosuje się ustawy PZP (małe zapytania).
Karta: https://<zamawiajacy>.e-zp.finn.pl/procurements/<id>/procurement.  robots.txt: wszystko dozwolone.
"""
import time
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse

from ..classify import classify_title
from ..http import post_json
from ..systemy import own

QUERY = ("query procurements($pagination: Pagination, $filters: ProcurementFilters) { procurements: "
         "procurements(pagination: $pagination, filters: $filters) { pageInfo { totalElements totalPages } "
         "content { id internalId bipPublishDate bzpId tedId submittingOffersDeadline "
         "submittingApplicationsDeadline name mode type published completed withdrawn } } }")
TYPES = {"DOST": "Dostawy", "USLU": "Usługi", "ROBO": "Roboty budowlane"}


def tenant(url: str) -> str | None:
    h = (urlparse(url if "://" in (url or "") else "https://" + (url or "")).hostname or "").lower()
    return h if h.endswith(".e-zp.finn.pl") and not h.startswith("pomoc.") else None


def _ts(v):
    if not v:
        return None
    try:  # UTC -> czas polski (zima +1, lato +2) w przybliżeniu przez zoneinfo
        from zoneinfo import ZoneInfo
        d = datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/Warsaw"))
        return d.strftime("%Y-%m-%dT%H:%M:%S")
    except (ValueError, ImportError):
        return v[:19]


def record(host: str, p: dict, buyer: str | None) -> dict:
    title = " ".join((p.get("name") or "").split())
    url = f"https://{host}/procurements/{p['id']}/procurement"
    return {
        "id": f"finn:{host}:{p['id']}", "source": "finn", "kind": classify_title(title), "title": title,
        "buyer": buyer, "buyer_nip": None, "city": None, "province": None,
        "published": _ts(p.get("bipPublishDate")),
        "deadline": _ts(p.get("submittingOffersDeadline") or p.get("submittingApplicationsDeadline")),
        "url": url, "docs_url": url,
        "ext": {"numer": p.get("internalId"), "bzp": p.get("bzpId"), "ted": p.get("tedId"),
                "rodzaj": TYPES.get(p.get("type"), p.get("type")), "tryb": p.get("mode")},
    }


def collect(store, urls: list[tuple[str, dict]], log=print, days: int = 30, budget_min: float = 40):
    t0 = time.time()
    st = store.state("finn")
    tenants = st.setdefault("tenants", {})
    for u, b in urls:
        h = tenant(u)
        if h and h not in tenants:
            tenants[h] = {"buyer": b.get("name")}
    for h, o in own(store, "finn", urls).items():  # własne domeny z tym samym programem (e-zp.pawlowice.pl)
        tenants.setdefault(h, {"buyer": o["buyer"]})
    since = (date.today() - timedelta(days=days)).isoformat()
    new = errors = opened = 0
    today, failed = date.today().isoformat(), []
    tenants.pop("pomoc.e-zp.finn.pl", None)  # strona pomocy, nie zamawiający
    for h in sorted(tenants):
        if time.time() - t0 > budget_min * 60:
            log("  finn: koniec budżetu czasu")
            break
        try:
            rows, pages, n = [], 1, 0
            while n < min(pages, 12):
                data = post_json(f"https://{h}/graphql", {
                    "operationName": "procurements", "query": QUERY,
                    "variables": {"pagination": {"page": n, "pageSize": 50, "sort": {"type": "DEFAULT", "order": "desc"}},
                                  "filters": {"onlyMyProcurements": None, "completed": False, "competition": False}},
                }, delay=2.0, timeout=60)
                pr = (data.get("data") or {}).get("procurements") or {}
                pages, n = (pr.get("pageInfo") or {}).get("totalPages") or 1, n + 1
                rows += pr.get("content") or []
            for p in rows:
                if not p.get("published") or p.get("withdrawn"):
                    continue
                dl = max(p.get("submittingOffersDeadline") or "", p.get("submittingApplicationsDeadline") or "")[:10]
                opened += dl >= today
                if (p.get("bipPublishDate") or "9")[:10] < since and dl < today:
                    continue
                if store.upsert(record(h, p, tenants[h].get("buyer"))):
                    new += 1
            tenants[h].pop("error", None)
        except RuntimeError as e:
            tenants[h]["error"] = str(e)[-200:]
            errors += 1
            failed.append(h)
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("finn", st)
    store.report("finn", opened, zrodel=len(tenants), bledy=failed)
    log(f"  finn: {len(tenants)} zamawiających, nowych {new}, z błędem {errors}")
    return new
