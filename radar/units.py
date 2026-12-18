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


def all_units(store) -> list[dict]:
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
