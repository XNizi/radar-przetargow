"""Czas polski w całej bazie.

API e-zamowienia.gov.pl (BZP i lista postępowań) podaje godziny w UTC, a platformy w czasie polskim.
Sprawdzone 21.12.2026: 487 z 488 tych samych przetargów miało w BZP termin dokładnie o godzinę wcześniejszy.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PL = ZoneInfo("Europe/Warsaw")
SOURCES = ("bzp", "ezamowienia")


def utc_to_pl(v: str | None) -> str | None:
    if not v:
        return None
    v = v[:19]
    if len(v) < 16:
        return v  # sama data
    return datetime.fromisoformat(v).replace(tzinfo=timezone.utc).astimezone(PL).strftime("%Y-%m-%dT%H:%M:%S")


def fix_old(store) -> int:
    """Przelicza rekordy zapisane przed poprawką (nie mają ext.czas = 'PL'). Można wołać wiele razy."""
    n = 0
    for _, (day, r) in store._index.items():
        if r["source"] in SOURCES and (r.get("ext") or {}).get("czas") != "PL":
            for k in ("published", "deadline"):
                r[k] = utc_to_pl(r.get(k))
            r["ext"] = {**(r.get("ext") or {}), "czas": "PL"}
            store._dirty.add(day)
            n += 1
    return n
