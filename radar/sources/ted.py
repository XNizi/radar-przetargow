"""TED (Dziennik Urzędowy UE) - ogłoszenia zamawiających z Polski lub z miejscem
realizacji w Polsce. Publiczne API wyszukiwania, bez klucza.

POST https://api.ted.europa.eu/v3/notices/search
"""
import time
from datetime import date, timedelta

import requests

from ..http import UA

API = "https://api.ted.europa.eu/v3/notices/search"
FIELDS = ["publication-number", "notice-title", "buyer-name", "buyer-city",
          "notice-type", "form-type", "publication-date",
          "deadline-receipt-tender-date-lot", "classification-cpv",
          "place-of-performance", "procedure-identifier"]

KIND = {"competition": "nowe", "planning": "inne", "result": "wynik",
        "dir-awa-pre": "wynik", "change": "zmiana", "cont-modif": "inne",
        "completion": "inne", "consultation": "inne"}


def _pick(v, lang="pol"):
    if isinstance(v, dict):
        val = v.get(lang) or next(iter(v.values()), None)
    else:
        val = v
    if isinstance(val, list):
        val = val[0] if val else None
    return val


def _deadline(v) -> str | None:
    """Części jednego przetargu miewają różne terminy: bierzemy najbliższy, który jeszcze nie minął."""
    days = sorted(str(x)[:10] for x in (v if isinstance(v, list) else [v]) if x)
    return next((d for d in days if d >= date.today().isoformat()), days[-1] if days else None)


def _post(body: dict, tries: int = 4):
    err = None
    for i in range(tries):
        try:
            r = requests.post(API, json=body, headers={"User-Agent": UA}, timeout=60)
            if r.status_code == 200:
                return r.json()
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        except requests.RequestException as e:
            err = str(e)
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"TED: {err}")


def _record(n: dict) -> dict:
    num = n["publication-number"]
    form = n.get("form-type")
    title = _pick(n.get("notice-title")) or ""
    if title.startswith("Polska – ") and title.count(" – ") >= 2:
        title = title.split(" – ", 2)[2]  # "Polska – kategoria – tytuł" -> tytuł
    dl = _deadline(n.get("deadline-receipt-tender-date-lot"))
    cpv = n.get("classification-cpv") or []
    nuts = [p for p in (n.get("place-of-performance") or []) if p.startswith("PL") and len(p) > 2]
    return {
        "id": f"ted:{num}",
        "source": "ted",
        "kind": KIND.get(form, "inne"),
        "title": title.strip(),
        "buyer": _pick(n.get("buyer-name")),
        "city": _pick(n.get("buyer-city")),
        "province": nuts[0][:4] if nuts else None,
        "cpv": ", ".join(dict.fromkeys(cpv)) or None,
        "published": (_pick(n.get("publication-date")) or "")[:10] or None,
        "deadline": (dl or "")[:10] or None,
        "url": f"https://ted.europa.eu/pl/notice/-/detail/{num}",
        "docs_url": f"https://ted.europa.eu/pl/notice/-/detail/{num}",
        "ext": {"noticeType": n.get("notice-type"), "formType": form,
                "procedure": n.get("procedure-identifier"), "nuts": nuts[:3] or None},
    }


def collect(store, days_back: int = 3, log=print):
    st = store.state("ted")
    today = date.today()
    start = today - timedelta(days=days_back)
    if st.get("last_full_day"):
        start = min(start, date.fromisoformat(st["last_full_day"]) + timedelta(days=1))
    start = max(start, today - timedelta(days=14))
    new = 0
    d = start
    while d <= today:
        q = f"(buyer-country=POL OR place-of-performance=POL) AND publication-date={d:%Y%m%d}"
        page, got, total = 1, 0, None
        while True:
            js = _post({"query": q, "fields": FIELDS, "limit": 250, "page": page,
                        "scope": "ALL", "paginationMode": "PAGE_NUMBER"})
            notices = js.get("notices") or []
            total = js.get("totalNoticeCount", total)
            for n in notices:
                if store.upsert(_record(n)):
                    new += 1
            got += len(notices)
            if len(notices) < 250 or (total is not None and got >= total):
                break
            page += 1
            time.sleep(1)
        log(f"  ted {d}: {got} z {total}")
        if total is not None and got < total:
            raise RuntimeError(f"TED {d}: pobrano {got} z {total}")
        if d < today:
            st["last_full_day"] = d.isoformat()
        d += timedelta(days=1)
    new += collect_open(store, log)
    store.save_state("ted", st)
    return new


def collect_open(store, log=print) -> int:
    """Wszystkie postępowania z Polski, które są jeszcze OTWARTE, niezależnie od daty publikacji: przetargi unijne
    mają terminy po 30-60 dni, więc samo czytanie ostatnich dni gubiło ok. 40% z nich. Przy okazji nowsze
    ogłoszenie o zmianie tego samego postępowania poprawia termin w ogłoszeniu pierwotnym."""
    today = date.today()
    new, read, lista, proc = 0, 0, 0, {}
    for field in ("deadline-receipt-tender-date-lot", "deadline-receipt-request-date-lot"):
        q = f"(buyer-country=POL OR place-of-performance=POL) AND {field}>={today:%Y%m%d}"
        page, got, total = 1, 0, None
        while True:
            js = _post({"query": q, "fields": FIELDS + ["deadline-receipt-request-date-lot"], "limit": 250, "page": page,
                        "scope": "ALL", "paginationMode": "PAGE_NUMBER"})
            notices = js.get("notices") or []
            total = js.get("totalNoticeCount", total)
            for n in notices:
                r = _record(n)
                if not r["deadline"]:
                    r["deadline"] = _deadline(n.get("deadline-receipt-request-date-lot"))
                new += bool(store.upsert(r))
                key = r["ext"].get("procedure")
                if key and r["deadline"]:
                    proc.setdefault(key, []).append((r["published"] or "", r["deadline"]))
            got += len(notices)
            if not notices or (total is not None and got >= total):
                break
            page += 1
            time.sleep(1)
        lista += total or got
        read += got
        log(f"  ted otwarte ({field.split('-')[2]}): {got} z {total}")
    last = {k: max(v)[1] for k, v in proc.items()}
    for _, r in list(store._index.values()):
        k = (r.get("ext") or {}).get("procedure") if r["source"] == "ted" and r["kind"] == "nowe" else None
        if k in last and (r.get("deadline") or "")[:10] != last[k] and last[k] >= today.isoformat():
            store.upsert({**r, "deadline": last[k]})
    store.report("ted", read, lista)
    return new
