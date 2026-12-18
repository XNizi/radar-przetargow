"""Rejestr Szkół i Placówek Oświatowych (RSPO) - szkoły, przedszkola, poradnie...

Korzystamy z tej samej usługi co publiczna wyszukiwarka rspo.gov.pl:
POST https://rspo.gov.pl/api/Institution?PageOffset=0&PageSize=1000  body: {"stateId": 12}
(stateId to id województwa ze słownika /api/Dictionary/Teryt/State/, 12 = śląskie).
Wynik: registry/rspo.jsonl
"""
import json
import time

import requests

from .http import UA

API = "https://rspo.gov.pl/api/Institution"
STATES = "https://rspo.gov.pl/api/Dictionary/Teryt/State/"
PUBLIC_LEAD = ("gmina", "miasto", "powiat", "województwo", "wojewodztwo", "skarb państwa", "minister")


def _post(params: dict, body: dict, tries: int = 4):
    err = None
    for i in range(tries):
        try:
            r = requests.post(API, params=params, json=body, timeout=60,
                              headers={"User-Agent": UA, "Content-Type": "application/json"})
            if r.status_code == 200:
                return r.json()
            err = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            err = str(e)
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"RSPO: {err}")


def _record(x: dict, state: str) -> dict:
    leads = [l.get("name") or "" for l in (x.get("leadAuthorities") or [])]
    public = any(any(k in l.lower() for k in PUBLIC_LEAD) for l in leads)
    www = (x.get("website") or "").strip() or None
    return {
        "rspo": x["rspo"], "name": x.get("name"), "regon": x.get("regon"),
        "type": (x.get("type") or {}).get("name"),
        "public": public, "lead": leads[:2] or None,
        "www": www, "email": x.get("email") or None,
        "city": (x.get("hqAddressLocality") or {}).get("name"),
        "zip": x.get("hqAddressZipCode"), "wojewodztwo": state.lower(),
        "liquidated": bool(x.get("liquidationDate")),
    }


def collect(store, state_ids=(12,), log=print, page_size: int = 1000):
    states = {s["id"]: s["name"] for s in requests.get(STATES, timeout=30, headers={"User-Agent": UA}).json()}
    path = store.root / "registry" / "rspo.jsonl"
    rows = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                rows[r["rspo"]] = r
    for sid in state_ids:
        off, total, got = 0, None, 0
        while total is None or off < total:
            js = _post({"PageOffset": off, "PageSize": page_size, "IsDescending": "false", "OrderBy": ""},
                       {"stateId": sid})
            total = js.get("totalCount", 0)
            items = js.get("items") or []
            for x in items:
                rows[x["rspo"]] = _record(x, states.get(sid, str(sid)))
            got += len(items)
            off += page_size
            time.sleep(1)
            if not items:
                break
        log(f"  rspo {states.get(sid)}: {got} z {total}")
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for k in sorted(rows):
            fh.write(json.dumps(rows[k], ensure_ascii=False, sort_keys=True) + "\n")
    tmp.replace(path)
    return len(rows)
