"""Wspólna lista jednostek do obchodu BIP-ów.

Łączy dwa źródła:
  registry/units.jsonl  - spis BIP z gov.pl (adres BIP, NIP, województwo)
  registry/buyers.jsonl - zamawiający z historii BZP (strona www, NIP/REGON)
"""
import json
import re
from urllib.parse import urlparse


def _host(u: str | None) -> str | None:
    if not u:
        return None
    if "://" not in u:
        u = "https://" + u
    try:
        h = (urlparse(u.strip()).hostname or "").lower()
    except ValueError:  # popsuty adres w rejestrze (np. nawiasy kwadratowe)
        return None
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


TERC_WOJ = {k[2:]: v for k, v in PROVINCE_CODES.items()}  # "24" -> "śląskie"


def load_spis(store) -> list[dict]:
    """Pełny spis podmiotów BIP (eksport XML z aplikacje.gov.pl) - registry/bip_spis.xml.gz."""
    import gzip
    import xml.etree.ElementTree as ET
    p = store.root / "registry" / "bip_spis.xml.gz"
    if not p.exists():
        return []
    root = ET.fromstring(gzip.decompress(p.read_bytes()))
    out = []
    for r in root.iter("row"):
        url = (r.findtext("url") or "").strip()
        if not url:
            continue
        terc = (r.findtext("communeTercCode/code") or "").strip()
        out.append({"id": (r.findtext("id") or "").strip(), "name": (r.findtext("name") or "").strip(),
                    "bip": url, "terc": terc, "wojewodztwo": TERC_WOJ.get(terc[:2]),
                    "gmina": (r.findtext("place") or "").strip() or None})
    return out


SPIS_URL = "https://www.gov.pl/web/bip/spis"  # "Informacje o aktywnych podmiotach w BIP" (ZIP z XML)


def download_spis(store, log=print) -> int:
    """Pobiera aktualny spis z gov.pl i zapisuje jako registry/bip_spis.xml.gz. Zwraca liczbę podmiotów."""
    import gzip
    import io
    import zipfile
    from .http import _session
    r = _session.get(SPIS_URL, timeout=120)
    r.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        names = [n for n in z.namelist() if n.lower().endswith(".xml")]
        if not names:
            raise RuntimeError(f"w archiwum spisu nie ma pliku XML: {z.namelist()}")
        xml = z.read(names[0])
    n = xml.count(b"<row>")
    if n < 5000:  # bezpiecznik: nie nadpisujemy dobrego spisu podejrzanie małym plikiem
        raise RuntimeError(f"spis ma tylko {n} podmiotów - nie nadpisuję")
    (store.root / "registry" / "bip_spis.xml.gz").write_bytes(gzip.compress(xml, mtime=0))
    log(f"spis BIP: {n} podmiotów ({names[0]})")
    return n


# typy z Katalogu Podmiotów Publicznych, których nie skanujemy (nie kupują przez własny BIP albo duble)
KPP_SKIP = re.compile(r"przedstawicielstwa na świecie|urzędy stanu cywilnego|izby |jednostki Krajowej Administracji|"
                      r"komornik|notariusz|kancelari", re.I)


def load_kpp(store) -> list[dict]:
    p = store.root / "registry" / "kpp.jsonl"
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("kategoria") != "PUBLIC" or KPP_SKIP.search(r.get("typ") or ""):
            continue
        out.append(r)
    return out


def _all_units(store) -> list[dict]:
    out, seen = [], set()
    # najpierw pełny spis BIP (ma województwo z kodu TERC dla każdego podmiotu)
    for u in load_spis(store):
        h = _host(u["bip"])
        key = (h, urlparse(u["bip"] if "://" in u["bip"] else "https://" + u["bip"]).path.rstrip("/")) if h else None
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"id": f"x{u['id']}", "name": u["name"], "nip": None, "bip": u["bip"],
                    "wojewodztwo": u["wojewodztwo"], "gmina": u["gmina"]})
    # Katalog Podmiotów Publicznych (COI): szkoły, przedszkola, OPS, DPS, kultura, sport... z całej Polski
    for u in load_kpp(store):
        www = (u["www"] if "://" in u["www"] else "https://" + u["www"]).strip()
        h = _host(www)
        key = (h, urlparse(www).path.rstrip("/")) if h else None
        if not key or key in seen:
            continue
        seen.add(key)
        out.append({"id": f"k{u['id']}", "name": u["name"], "nip": u.get("nip") or u.get("regon"), "bip": www,
                    "wojewodztwo": u.get("wojewodztwo"), "gmina": u.get("gmina"), "typ": u.get("typ")})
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
        # strona przetargów podana w ogłoszeniach, inna niż www (np. zamowienia.szpitalciechanow.com.pl)
        st = store.state("systemy")
        hosts = {(k[0] or "").removeprefix("www.") for k in seen}
        for line in p.read_text(encoding="utf-8").splitlines():
            b = json.loads(line) if line.strip() else {}
            url = b.get("platform") or ""
            url = url if "://" in url else "https://" + url
            h = _host(url)
            e = st.get(h or "")
            if not e or e.get("system") or e.get("error") or h.removeprefix("www.") in hosts:
                continue
            hosts.add(h.removeprefix("www."))
            out.append({"id": f"p{b['key']}", "name": b.get("name"), "nip": b["key"],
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
