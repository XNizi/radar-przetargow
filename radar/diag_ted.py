"""Diagnostyka: czy TED i BZP pozwalają zapytać wprost o postępowania z terminem w przyszłości."""
import json
import sys
from datetime import date

from .sources.ted import _post
from .http import get_json, get
from .sources import ezamowienia, bzp


def main(_):
    t = f"{date.today():%Y%m%d}"
    for q in (f"buyer-country=POL AND deadline-receipt-tender-date-lot>={t}",
              f"(buyer-country=POL OR place-of-performance=POL) AND deadline-receipt-tender-date-lot>={t}",
              f"(buyer-country=POL OR place-of-performance=POL) AND deadline-receipt-request-date-lot>={t}",
              f"(buyer-country=POL OR place-of-performance=POL) AND form-type=competition AND publication-date>=20261101"):
        for mode in ("PAGE_NUMBER", "ITERATION"):
            try:
                js = _post({"query": q, "fields": ["publication-number", "deadline-receipt-tender-date-lot", "form-type", "publication-date"],
                            "limit": 5, "page": 1, "scope": "ALL", "paginationMode": mode})
                print(q, mode, js.get("totalNoticeCount"), json.dumps(js.get("notices"))[:500])
            except Exception as e:  # noqa: BLE001
                print(q, mode, "BŁĄD", str(e)[:300])
    for extra in ({"SubmittingOffersDateFrom": date.today().isoformat()}, {"submittingOffersDateFrom": date.today().isoformat()}):
        try:
            b = get_json(bzp.API, params={"NoticeType": "ContractNotice", "PublicationDateFrom": "2026-11-01", "PublicationDateTo": date.today().isoformat(), "PageSize": 5, **extra})
            print("bzp", extra, len(b), [(x.get("publicationDate"), x.get("submittingOffersDate")) for x in b])
        except Exception as e:  # noqa: BLE001
            print("bzp", extra, str(e)[:200])
    for n in (1, 10, 30, 60, 100, 200):
        b = get_json(ezamowienia.API, params={"SortingColumnName": "InitiationDate", "SortingDirection": "DESC", "PageNumber": n, "PageSize": 100})
        print("ezam", n, len(b), b and (b[0].get("initiationDate"), b[-1].get("initiationDate"), sum((x.get("submissionOffersDate") or "") > date.today().isoformat() for x in b)))


if __name__ == "__main__":
    main(sys.argv[1])
