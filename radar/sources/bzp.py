"""Biuletyn Zamówień Publicznych (e-Zamówienia) - publiczne API bez klucza.

Endpoint: https://ezamowienia.gov.pl/mo-board/api/v1/notice
Stronicowanie: PageSize<=100 + SearchAfter=<objectId ostatniego rekordu>.
"""
import re
from datetime import date, timedelta

from ..classify import BZP_KIND
from ..czas import utc_to_pl
from ..http import get_json

API = "https://ezamowienia.gov.pl/mo-board/api/v1/notice"
NOTICE_URL = "https://ezamowienia.gov.pl/mo-client-board/bzp/notice-details/id/{}"
TENDER_URL = "https://ezamowienia.gov.pl/mp-client/search/list/{}"

# wszystkie krajowe typy ogłoszeń BZP (słownik: /mo-board/api/v1/glossary?glossaryType=noticeType)
NOTICE_TYPES = [
    "ContractNotice",              # ogłoszenie o zamówieniu
    "SmallContractNotice",         # zamówienie bez obowiązku stosowania Pzp
    "CompetitionNotice",           # konkurs
    "ConcessionNotice",            # koncesja
    "NoticeUpdateNotice",          # zmiana ogłoszenia
    "NoticeUpdateConcession",
    "TenderResultNotice",          # wynik postępowania
    "CompetitionResultNotice",
    "AgreementIntentionNotice",    # zamiar zawarcia umowy (np. wolna ręka)
    "ConcessionIntentionAgreementNotice",
    "ConcessionAgreementNotice",
    "AgreementUpdateNotice",       # zmiana umowy
    "ConcessionUpdateAgreementNotice",
    "ContractPerformingNotice",    # wykonanie umowy
    "CircumstancesFulfillmentNotice",
]
# TenderPlanNotice (plany postępowań) - ten endpoint go nie obsługuje (HTTP 400)


def _day_notices(notice_type: str, day: str):
    after = ""
    for _ in range(500):  # bezpiecznik: max 50 000 rekordów dziennie na typ
        params = {
            "NoticeType": notice_type,
            "PublicationDateFrom": day,
            "PublicationDateTo": day,
            "PageSize": 100,
        }
        if after:
            params["SearchAfter"] = after
        batch = get_json(API, params=params, delay=1.5, tries=6, retry_403=True)
        if not batch:
            return
        yield from batch
        if len(batch) < 100:
            return
        after = batch[-1]["objectId"]
    raise RuntimeError(f"BZP {notice_type} {day}: przekroczony bezpiecznik stron")


def _record(n: dict) -> dict:
    tender = n.get("tenderId")
    return {
        "id": f"bzp:{n['objectId']}",
        "source": "bzp",
        "kind": BZP_KIND.get(n.get("noticeType"), "inne"),
        "title": (n.get("orderObject") or "").strip(),
        "buyer": n.get("organizationName"),
        "buyer_nip": (n.get("organizationNationalId") or "").replace("-", "") or None,
        "city": n.get("organizationCity"),
        "province": n.get("organizationProvince"),
        "cpv": n.get("cpvCode") or None,
        "published": utc_to_pl(n.get("publicationDate")),
        "deadline": utc_to_pl(n.get("submittingOffersDate")),
        "url": NOTICE_URL.format(n["objectId"]),
        "docs_url": TENDER_URL.format(tender) if tender else None,
        "ext": {"czas": "PL", 
            "noticeType": n.get("noticeType"),
            "bzpNumber": n.get("bzpNumber"),
            "noticeNumber": n.get("noticeNumber"),
            "tenderId": tender,
            "belowEU": n.get("isTenderAmountBelowEU"),
            "contractors": n.get("contractors") or None,
            # gdzie toczy się postępowanie (platforma) - do pomiaru pokrycia platform
            "platform_url": _platform(n),
        },
    }


_PLATFORM_RX = re.compile(r"Adres strony internetowej prowadzonego postępowania:?\s*(\S+)")


def _platform(n: dict) -> str | None:
    if n.get("noticeType") not in ("ContractNotice", "SmallContractNotice", "CompetitionNotice", "ConcessionNotice"):
        return None
    text = re.sub(r"<[^>]+>", " ", n.get("htmlBody") or "").replace("&nbsp;", " ")
    m = _PLATFORM_RX.search(text)
    if not m:
        return None
    u = m.group(1).strip().rstrip(".,;")
    return u if u.startswith("http") else "https://" + u


def collect(store, days_back: int = 2, log=print):
    st = store.state("bzp")
    today = date.today()
    start = today - timedelta(days=days_back)
    if st.get("last_full_day"):
        start = min(start, date.fromisoformat(st["last_full_day"]) + timedelta(days=1))
    start = max(start, today - timedelta(days=14))  # nie cofamy się w nieskończoność
    new = 0
    failed = []
    d = start
    while d <= today:
        day = d.isoformat()
        day_ok = True
        for t in NOTICE_TYPES:
            cnt = 0
            try:
                for n in _day_notices(t, day):
                    cnt += 1
                    if store.upsert(_record(n)):
                        new += 1
            except RuntimeError as e:
                day_ok = False
                failed.append(f"{day} {t}: {e}")
            if cnt:
                log(f"  bzp {day} {t}: {cnt}")
        if d < today and day_ok and st.get("last_full_day", "") >= (d - timedelta(days=1)).isoformat() or (d < today and day_ok and not st.get("last_full_day")):
            st["last_full_day"] = day
        d += timedelta(days=1)
    if not st.get("cofniete"):
        # jednorazowo: ogłoszenia sprzed startu radaru, które są jeszcze otwarte (terminy bywają po 60 dni i więcej)
        now, ok = today.isoformat(), True
        for back in range(1, 91):
            day = (today - timedelta(days=back)).isoformat()
            for t in ("ContractNotice", "SmallContractNotice", "CompetitionNotice", "ConcessionNotice"):
                try:
                    for n in _day_notices(t, day):
                        r = _record(n)
                        if (r["deadline"] or "")[:10] >= now:
                            new += bool(store.upsert(r))
                except RuntimeError as e:
                    ok = False
                    log(f"  bzp wstecz {day} {t}: {str(e)[-80:]}")
        if ok:
            st["cofniete"] = now
        log(f"  bzp: cofnięcie o 90 dni {'pełne' if ok else 'z błędami, powtórzę'}, razem nowych {new}")
    store.save_state("bzp", st)
    if failed:
        # dzień z błędem nie jest oznaczony jako kompletny - następny przebieg go powtórzy
        raise RuntimeError("BZP: nie pobrano " + "; ".join(failed[:5]))
    return new
