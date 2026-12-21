"""Platforma e-Zamówienia - lista postępowań (także poniżej progu, bez ogłoszenia w BZP).

Endpoint: https://ezamowienia.gov.pl/mp-readmodels/api/Search/SearchTenders
Sortujemy po dacie wszczęcia malejąco i idziemy, aż dojdziemy do starszych niż ostatnio.
"""
from datetime import datetime, timedelta, timezone

from ..classify import classify_title
from ..czas import utc_to_pl
from ..http import get_json

API = "https://ezamowienia.gov.pl/mp-readmodels/api/Search/SearchTenders"
TENDER_URL = "https://ezamowienia.gov.pl/mp-client/search/list/{}"


def _record(t: dict) -> dict:
    return {
        "id": f"ezp:{t['objectId']}",
        "source": "ezamowienia",
        "kind": classify_title(t.get("title") or ""),
        "title": (t.get("title") or "").strip(),
        "buyer": t.get("organizationName"),
        "city": t.get("organizationCity"),
        "province": t.get("organizationProvince"),
        "published": utc_to_pl(t.get("initiationDate")),
        "deadline": utc_to_pl(t.get("submissionOffersDate")),
        "url": TENDER_URL.format(t["objectId"]),
        "docs_url": TENDER_URL.format(t["objectId"]),
        "ext": {
            "czas": "PL",
            "bzpNumber": t.get("bzpNumber"),
            "tenderType": t.get("tenderType"),
            "tenderState": t.get("tenderState"),
            "belowEU": t.get("isTenderAmountBelowEU"),
            "ted": t.get("tedContractNoticeNumber"),
        },
    }


def collect(store, log=print, max_pages: int = 60):
    st = store.state("ezamowienia")
    since = st.get("newest_seen")
    if not since:
        since = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()[:19]
    newest = since
    new = 0
    for page in range(1, max_pages + 1):
        batch = get_json(API, params={
            "SortingColumnName": "InitiationDate",
            "SortingDirection": "DESC",
            "PageNumber": page,
            "PageSize": 100,
        }, delay=0.8)
        if not batch:
            break
        stop = False
        for t in batch:
            init = (t.get("initiationDate") or "")[:19]
            if init and init > newest:
                newest = init
            if init and init < since:
                stop = True
                continue
            if store.upsert(_record(t)):
                new += 1
        log(f"  ezamowienia strona {page}: {len(batch)}")
        if stop:
            break
    st["newest_seen"] = newest
    store.save_state("ezamowienia", st)
    return new
