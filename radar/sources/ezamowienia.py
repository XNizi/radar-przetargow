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


def collect(store, log=print, max_pages: int = 160, days: int = 90):
    st = store.state("ezamowienia")
    # lista jest wg daty WSZCZĘCIA, a postępowania pojawiają się i zmieniają termin później, więc codziennie
    # czytamy całe 90 dni wstecz (ok. 100 stron); starsze niż 30 dni zapisujemy tylko, gdy są jeszcze otwarte
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()[:19]
    recent = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()[:19]
    now = datetime.now(timezone.utc).isoformat()[:19]
    newest = st.get("newest_seen") or since
    new = opened = 0
    done = False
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
            is_open = (t.get("submissionOffersDate") or "")[:19] > now
            opened += is_open
            if init < recent and not is_open and not store.has(f"ezp:{t['objectId']}"):
                continue
            if store.upsert(_record(t)):
                new += 1
        if stop:
            done = True
            break
    log(f"  ezamowienia: stron {page}, otwartych {opened}, nowych {new}")
    store.report("ezamowienia", opened, do_konca=done)
    st["newest_seen"] = newest
    store.save_state("ezamowienia", st)
    return new
