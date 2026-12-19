"""Katalog Podmiotów Publicznych (COI) z dane.gov.pl - zbiór 3520, publikowany co miesiąc.

Plik CSV (~45 MB, separator ';'): KPPID, nazwa, status, kategoria (PUBLIC/...), typ i podtyp podmiotu,
REGON, NIP, województwo/powiat/gmina siedziby, Strona www, adres ESP i e-doręczeń.
To najpełniejsza państwowa lista podmiotów publicznych: szkoły, przedszkola, OPS-y, DPS-y,
domy kultury, biblioteki, spółki komunalne... - z adresem strony.
Zapisujemy tylko aktywne podmioty z adresem www do registry/kpp.jsonl.
"""
import csv
import io
import json

from .http import _session

DATASET = "https://api.dane.gov.pl/1.4/datasets/3520/resources"


def latest_csv(log=print) -> str:
    best = None
    for page in (1, 2, 3):
        r = _session.get(DATASET, params={"page": page, "per_page": 20}, timeout=60)
        r.raise_for_status()
        for res in r.json().get("data") or []:
            a = res.get("attributes") or {}
            for f in a.get("files") or []:
                if f.get("format") == "csv" and f.get("download_url"):
                    key = a.get("created") or ""
                    if not best or key > best[0]:
                        best = (key, f["download_url"], a.get("title"))
    if not best:
        raise RuntimeError("nie znaleziono pliku CSV w zbiorze 3520")
    log(f"KPP: najnowszy plik {best[2]} ({best[0][:10]})")
    return best[1]


def collect(store, log=print) -> int:
    url = latest_csv(log)
    r = _session.get(url, timeout=600)
    r.raise_for_status()
    text = r.content.decode("utf-8-sig", errors="replace")
    rows = csv.DictReader(io.StringIO(text), delimiter=";")
    out, total, types = [], 0, {}
    for row in rows:
        total += 1
        if (row.get("Status") or "").upper() != "ACTIVE":
            continue
        www = (row.get("Strona www") or "").strip()
        if not www or "." not in www:
            continue
        typ = (row.get("Typ podmiotu") or "").strip()
        types[typ] = types.get(typ, 0) + 1
        out.append({
            "id": row.get("KPPID"), "name": (row.get("Nazwa podmiotu") or "").strip(),
            "kategoria": row.get("Kategoria podmiotu"), "typ": typ, "podtyp": (row.get("Podtyp podmiotu") or "").strip(),
            "regon": (row.get("REGON") or "").strip() or None, "nip": (row.get("NIP") or "").strip() or None,
            "wojewodztwo": (row.get("Województwo siedziby") or "").strip().lower() or None,
            "powiat": row.get("Powiat siedziby"), "gmina": row.get("Gmina siedziby"),
            "miasto": row.get("Miasto siedziby"), "www": www,
        })
    if total < 10000 or len(out) < 5000:
        raise RuntimeError(f"KPP: podejrzanie mało danych ({total} wierszy, {len(out)} z www) - nie nadpisuję")
    p = store.root / "registry" / "kpp.jsonl"
    with p.open("w", encoding="utf-8") as fh:
        for u in out:
            fh.write(json.dumps(u, ensure_ascii=False) + "\n")
    top = sorted(types.items(), key=lambda kv: -kv[1])[:25]
    log(f"KPP: wierszy {total}, aktywnych z www {len(out)}")
    for t, n in top:
        log(f"  {n:6d}  {t}")
    return len(out)
