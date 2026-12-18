"""Wspólna lista jednostek do obchodu BIP-ów.

Łączy dwa źródła:
  registry/units.jsonl  - spis BIP z gov.pl (adres BIP, NIP, województwo)
  registry/buyers.jsonl - zamawiający z historii BZP (strona www, NIP/REGON)
"""
import json
from urllib.parse import urlparse


def _host(u: str | None) -> str | None:
    if not u:
        return None
    if "://" not in u:
        u = "https://" + u
    h = (urlparse(u).hostname or "").lower()
    return h or None


PROVINCE_CODES = {"PL02": "dolnośląskie", "PL04": "kujawsko-pomorskie", "PL06": "lubelskie",
                  "PL08": "lubuskie", "PL10": "łódzkie", "PL12": "małopolskie", "PL14": "mazowieckie",
                  "PL16": "opolskie", "PL18": "podkarpackie", "PL20": "podlaskie", "PL22": "pomorskie",
                  "PL24": "śląskie", "PL26": "świętokrzyskie", "PL28": "warmińsko-mazurskie",
                  "PL30": "wielkopolskie", "PL32": "zachodniopomorskie"}


def norm_region(v: str | None) -> str | None:
    if not v:
        return None
    v = v.strip()
    return PROVINCE_CODES.get(v.upper()[:4], v.lower())


def all_units(store, region: str | None = None) -> list[dict]:
    out = _all_units(store)
    for u in out:
        u["wojewodztwo"] = norm_region(u.get("wojewodztwo"))
    if region:
        r = norm_region(region)
        out = [u for u in out if u.get("wojewodztwo") == r]
    return out


def _all_units(store) -> list[dict]:
    out, seen = [], set()
    for u in store.load_registry().values():
        h = _host(u.get("bip"))
        key = (h, urlparse(u.get("bip") or "").path.rstrip("/")) if h else None
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"id": f"r{u['id']}", "name": u.get("name"), "nip": u.get("nip"),
                    "bip": u.get("bip"), "wojewodztwo": u.get("wojewodztwo"),
                    "gmina": u.get("gmina") or u.get("city")})
    p = store.root / "registry" / "buyers.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            b = json.loads(line)
            www = b.get("www")
            h = _host(www)
            if not h:
                continue
            url = www if "://" in www else "https://" + www
            key = (h, urlparse(url).path.rstrip("/"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"id": f"b{b['key']}", "name": b.get("name"), "nip": b["key"],
                        "bip": url, "wojewodztwo": b.get("province"), "gmina": b.get("city")})
    # jednostki obsługujące szkoły (CUW, ZEAS...) i strony organów prowadzących
    p = store.root / "registry" / "obsluga.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if not r.get("www"):
                continue
            h = _host(r["www"])
            key = (h, urlparse(r["www"]).path.rstrip("/"))
            if not h or key in seen:
                continue
            seen.add(key)
            out.append({"id": f"o{r['key']}", "name": r.get("name"), "nip": r["key"],
                        "bip": r["www"], "wojewodztwo": r.get("wojewodztwo"), "gmina": r.get("city"),
                        "kind": r.get("kind")})
    # szkoły, przedszkola, poradnie z RSPO (tylko publiczne i z adresem www)
    p = store.root / "registry" / "rspo.jsonl"
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r.get("liquidated") or not r.get("public") or not r.get("www"):
                continue
            url = r["www"] if "://" in r["www"] else "https://" + r["www"]
            h = _host(url)
            key = (h, urlparse(url).path.rstrip("/"))
            if not h or key in seen:
                continue
            seen.add(key)
            out.append({"id": f"s{r['rspo']}", "name": r.get("name"), "nip": r.get("regon"),
                        "bip": url, "wojewodztwo": r.get("wojewodztwo"), "gmina": r.get("city"),
                        "kind": "oswiata"})
    return out
