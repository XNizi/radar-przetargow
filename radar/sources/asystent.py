"""Asystent Postępowania (asystent.postepowania.pl) - publiczne listy postępowań zamawiających, bez logowania.

  GET https://api.postepowania.pl/api/public/organizations/<org>/orders?page=N
  GET https://api.postepowania.pl/api/public/organizations/<org>/other_entity/<jednostka>/orders?page=N
Spisu organizacji nie ma - adresy (/org/<org>[/org/<jednostka>]) bierzemy z ogłoszeń BZP. Godziny w czasie polskim.
"""
import re
from datetime import date, datetime, timedelta, timezone

from ..classify import classify_title
from ..http import get_json

API = "https://api.postepowania.pl/api/public/organizations/"
WEB = "https://asystent.postepowania.pl/org/"
_ORG = re.compile(r"asystent\.postepowania\.pl/org/([\w-]+)(?:/org/([\w-]+))?", re.I)


def org(url: str | None) -> str | None:
    m = _ORG.search(url or "")
    return None if not m else m[1] + (f"/org/{m[2]}" if m[2] else "")


def record(o: dict, key: str, buyer: str | None, nip: str | None) -> dict:
    title = " ".join((o.get("name") or "").split())
    a, b = o.get("actual_dates") or {}, o.get("original_dates") or {}
    dl = a.get("offers_send_date") or b.get("offers_send_date")
    url = f"{WEB}{key}/postepowania/{o['id']}"
    return {
        "id": f"asyst:{o['id']}", "source": "asystent", "kind": classify_title(title), "title": title,
        "buyer": buyer, "buyer_nip": nip, "city": None, "province": None, "cpv": None,
        "published": (o.get("published_at") or "").replace(" ", "T")[:19] or None,
        "deadline": (dl or "").replace(" ", "T")[:19] or None, "url": url, "docs_url": url,
        "ext": {"numer": o.get("identifier"), "tryb": o.get("procedure_text"), "rodzaj": o.get("type_text")},
    }


def collect(store, urls: list[tuple[str, dict]], log=print, days: int = 30, max_pages: int = 10):
    st = store.state("asystent")
    orgs = st.setdefault("orgs", {})
    for u, _ in urls:
        k = org(u)
        if k:
            orgs.setdefault(k, {})
            orgs.setdefault(k.split("/")[0], {})  # organizacja nadrzędna też może mieć własne postępowania
    since, today, new, errors = (date.today() - timedelta(days=days)).isoformat(), date.today().isoformat(), 0, 0
    opened, failed = 0, []
    for k, e in sorted(orgs.items()):
        base = API + k.replace("/org/", "/other_entity/")
        try:
            if not e.get("name"):
                d = get_json(base, delay=1.0)
                d = next((v for v in d.values() if isinstance(v, dict) and v.get("name")), {}) if isinstance(d, dict) else {}
                e.update({"name": d.get("name"), "nip": d.get("nip")})
            for page in range(1, max_pages + 1):
                d = get_json(f"{base}/orders", params={"page": page}, delay=1.0)
                rows = d.get("orders") or []
                stale = 0
                for o in rows:
                    r = record(o, k, e.get("name"), e.get("nip"))
                    opened += (r["deadline"] or "")[:10] >= today
                    if (r["published"] or "9")[:10] < since and (r["deadline"] or "")[:10] < today:
                        stale += 1
                        continue
                    new += bool(store.upsert(r))
                if not rows or stale == len(rows) or page >= ((d.get("meta") or {}).get("last_page") or 1):
                    break
            e.pop("error", None)
        except RuntimeError as x:
            e["error"] = str(x)[-160:]
            errors += 1
            failed.append(k)
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("asystent", st)
    store.report("asystent", opened, zrodel=len(orgs), bledy=failed)
    log(f"  asystent: {len(orgs)} zamawiających, nowych {new}, z błędem {errors}")
    return new
