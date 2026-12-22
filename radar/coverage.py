"""Pomiar pokrycia platform zakupowych.

Wzorzec: BZP. Każde ogłoszenie o zamówieniu w BZP podaje "Adres strony internetowej
prowadzonego postępowania" - czyli platformę, na której przetarg naprawdę się toczy.
Dla każdej platformy liczymy, jaki odsetek tych przetargów mamy też w jej własnym zbieraczu.

Dopasowanie:
- dokładne, gdy adres wskazuje konkretne postępowanie (platformazakupowa /transakcja/ID,
  e-Zamówienia ocds-...),
- przybliżone (zamawiający + tytuł), gdy adres to tylko profil zamawiającego.
Wynik: state/coverage.json + sekcja "Pokrycie platform" w zestawieniu.
"""
import difflib
import gzip
import json
import re
import unicodedata
from datetime import date, timedelta
from urllib.parse import urlparse

from . import systemy
from .buyers import system_of

# platformy, które zbieramy -> (źródło w bazie, próg alarmu w %)
COLLECTED = {
    "e-Zamówienia": ("ezamowienia", 90),
    "platformazakupowa.pl": ("platformazakupowa", 85),
    "ezamawiajacy.pl (Marketplanet)": ("ezamawiajacy", 80),
    "logintrade": ("logintrade", 80),
    "ProEbiz (Josephine)": ("josephine", 80),
    "eb2b": ("eb2b", 80),
    "SIDAS PZP": ("sidas", 80),
    "finn": ("finn", 80),
    "PZP (ZETO)": ("pzp", 80),
    "Asystent Postępowania": ("asystent", 80),
}
_STOP = {"w", "we", "z", "i", "oraz", "na", "dla", "do", "od", "o", "po", "przez", "a", "the"}


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", (t or "").lower().replace("ł", "l"))
    t = "".join(c for c in t if not unicodedata.combining(c))
    return " ".join(w for w in re.sub(r"[^a-z0-9]+", " ", t).split() if w not in _STOP)


def _tokens(t: str) -> set[str]:
    return set(_norm(t).split())


def _contain(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    return len(small & big) / len(small)


def same_buyer(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    if min(len(ta), len(tb)) >= 2 and _contain(ta, tb) >= 0.8:
        return True
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio() >= 0.88


def same_title(a: str, b: str) -> bool:
    na, nb = _norm(a), _norm(b)
    if min(len(na), len(nb)) >= 25 and (na in nb or nb in na):
        return True
    ta, tb = set(na.split()), set(nb.split())
    score = max(difflib.SequenceMatcher(None, na, nb).ratio(),
                _contain(ta, tb) if min(len(ta), len(tb)) >= 4 else 0.0)
    return score >= 0.85


def _long(t: str) -> set[str]:
    return {w for w in _norm(t).split() if len(w) >= 4}


_GENERIC_BUYER = {w[:6] for w in (
    "gmina gminy gminny gminna miasto miasta miejski miejska powiat powiatu powiatowy powiatowe urzad urzedu starostwo "
    "zespol szkol szkola szkoly podstawowa przedszkole osrodek centrum pomocy spolecznej uslug wspolnych zaklad "
    "zarzad szpital publiczny samodzielny opieki zdrowotnej spolka ograniczona odpowiedzialnoscia akcyjna wojewodzki "
    "panstwowe gospodarstwo lesne lasy nadlesnictwo dyrekcja instytut uniwersytet politechnika imienia polska").split()}


def _buyer_stems(t: str | None) -> set[str]:
    return {w[:6] for w in _long(t or "")} - _GENERIC_BUYER


def same_tender(r: dict, c: dict) -> bool:
    """Ten sam przetarg w BZP (r) i na platformie (c), choć zapisany inaczej: na platformie tytuł bywa z sygnaturą,
    a zamawiającym jest urząd zamiast jednostki. Prawie te same słowa ORAZ ten sam dzień terminu albo wspólna
    nazwa zamawiającego; różne terminy wykluczają."""
    if same_buyer(r.get("buyer") or "", c.get("buyer") or "") and same_title(r.get("title") or "", c.get("title") or ""):
        return True
    a, b = _long(r.get("title") or ""), _long(c.get("title") or "")
    if min(len(a), len(b)) < 3 or len(a & b) / min(len(a), len(b)) < 0.8:
        return False
    da, db = (r.get("deadline") or "")[:10], (c.get("deadline") or "")[:10]
    if da and db:
        return da == db
    return bool(_buyer_stems(r.get("buyer")) & _buyer_stems(c.get("buyer")))


def expected_id(platform_url: str, rec: dict) -> str | None:
    """Id rekordu, pod którym to postępowanie powinno być w naszej bazie (gdy da się to wyliczyć)."""
    u = platform_url or ""
    h = (urlparse(u).hostname or "").lower()
    m = re.search(r"platformazakupowa\.pl/transakcja/(\d+)", u)
    if m:
        return f"pz:{m.group(1)}"
    # ezamawiajacy: numer w adresie z BZP to numer postępowania, a nasze id to numer ogłoszenia -
    # nie da się ich porównać, więc zostaje dopasowanie po zamawiającym i tytule
    m = re.search(r"/zapytania_email,(\d+),", u)
    if m and h.endswith("logintrade.net"):
        return f"lt:{h}:{m.group(1)}"
    m = re.search(r"/procurements/(\d+)", u)
    if m:
        return f"finn:{h}:{m.group(1)}"
    m = re.search(r"sidaspzp\.pl/zamowienia/([0-9a-f-]{36})", u)
    if m:
        return f"sidas:{m.group(1)}"
    m = re.search(r"open-preview-auction\.html/(\d+)", u)
    if m:
        return f"eb2b:{h}:{m.group(1)}"
    m = re.search(r"proebiz\.com/\w+/tender/(\d+)", u)
    if m:
        return f"jos:{m.group(1)}"
    m = re.search(r"/#/offer/([0-9a-f-]{36})", u)
    if m:
        return f"pzp:{h}:{m.group(1)}"
    m = re.search(r"asystent\.postepowania\.pl/.*postepowania/(\d+)", u)
    if m:
        return f"asyst:{m.group(1)}"
    m = re.search(r"(ocds-148610-[0-9a-f-]{36})", u)
    if m:
        return f"ezp:{m.group(1)}"
    return None


def _joined(store) -> dict[str, set[str]]:
    """id ogłoszenia -> źródła, w których mamy ten sam przetarg."""
    p = store.root / "views" / "przetargi.jsonl.gz"
    if not p.exists():
        return {}
    out = {}
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        for line in fh:
            z = json.loads(line)["zrodla"]
            if len(z) > 1:
                src = {x["source"] for x in z}
                for x in z:
                    out[x["id"]] = src
    return out


def measure(store, days: int = 14, today: date | None = None) -> dict:
    today = today or date.today()
    since = (today - timedelta(days=days)).isoformat()
    all_recs = [rec for _, rec in store._index.values()]
    by_src: dict[str, list[dict]] = {}
    for r in all_recs:
        by_src.setdefault(r["source"], []).append(r)
    ids = {r["id"] for r in all_recs}
    # od kiedy działa dany zbieracz - wcześniejszych przetargów nie liczymy mu jako braków
    started = {s: min((r.get("first_seen") or "9")[:10] for r in rs) for s, rs in by_src.items()}

    # z czym złączył je model (widok po dedupe) - jedno źródło prawdy dla raportu i dla listy
    joined = _joined(store)
    own = store.state("systemy")
    present = set(store.state("dedupe").get("na_platformie") or [])

    ref = [r for r in by_src.get("bzp", []) if r["kind"] == "nowe"
           and (r.get("published") or "")[:10] >= since
           and (r.get("ext") or {}).get("noticeType") in ("ContractNotice", "SmallContractNotice")]
    out = {"od": since, "do": today.isoformat(), "bzp_z_adresem": 0, "bzp_bez_adresu": 0, "platformy": {}}
    for r in ref:
        ext = r.get("ext") or {}
        purl = ext.get("platform_url")
        if not purl:  # starsze rekordy (sprzed zapisywania adresu) - nie zgadujemy
            out["bzp_bez_adresu"] += 1
            continue
        out["bzp_z_adresem"] += 1
        system = system_of((urlparse(purl).hostname or "").lower())
        system = systemy.name_of(own, systemy.host_of(purl) or "") or system
        if "ezamowienia.gov.pl" in purl:
            system = "e-Zamówienia"
        p = out["platformy"].setdefault(system, {"bzp": 0, "mamy": 0, "dokladnie": 0, "przyblizenie": 0,
                                                  "braki": [], "zbieramy": system in COLLECTED})
        p["bzp"] += 1
        if system not in COLLECTED:
            continue
        src = COLLECTED[system][0]
        # zbieracze list "aktualnych" widzą tylko postępowania otwarte w chwili zbierania:
        # liczymy przetarg, jeśli opublikowano go po starcie zbieracza albo termin ofert był jeszcze otwarty
        st0 = started.get(src, "9")
        # e-Zamówienia czytamy od najnowszych, więc starszych niż start zbieracza nie ma tam z założenia
        opened = src != "ezamowienia" and (r.get("deadline") or "")[:10] > st0
        if (r.get("published") or "")[:10] < st0 and not opened:
            p["bzp"] -= 1
            continue
        eid = expected_id(purl, r)
        if src in joined.get(r["id"], ()) or r["id"] in present:
            p["mamy"] += 1
            p["dokladnie" if eid in ids else "przyblizenie"] += 1
            continue
        if eid:
            if eid in ids:
                p["mamy"] += 1
                p["dokladnie"] += 1
                continue
        else:
            hit = not joined and any(same_tender(r, c) for c in by_src.get(src, []))
            if hit:
                p["mamy"] += 1
                p["przyblizenie"] += 1
                continue
        if len(p["braki"]) < 25:
            p["braki"].append({"tytul": (r.get("title") or "")[:120], "zamawiajacy": r.get("buyer"),
                               "bzp": r["url"], "platforma": purl, "oczekiwane_id": eid})
    for name, p in out["platformy"].items():
        p["procent"] = round(100 * p["mamy"] / p["bzp"], 1) if p["zbieramy"] and p["bzp"] else None
        if p["zbieramy"]:
            p["prog"] = COLLECTED[name][1]
    tot = out["bzp_z_adresem"] or 1
    out["niezbierane_procent"] = round(100 * sum(p["bzp"] for p in out["platformy"].values()
                                                 if not p["zbieramy"]) / tot, 1)
    return out


def markdown(cov: dict) -> list[str]:
    lines = ["## Pokrycie platform (wzorzec: BZP, ostatnie 14 dni)", "",
             "| Platforma | Przetargów w BZP | Mamy | % | Stan |", "|---|---|---|---|---|"]
    rows = sorted(cov["platformy"].items(), key=lambda kv: -kv[1]["bzp"])
    for name, p in rows:
        if p["zbieramy"]:
            pct = p["procent"]
            ok = pct is not None and pct >= p["prog"]
            state = "✅" if ok else f"❌ poniżej {p['prog']}%"
            lines.append(f"| {name} | {p['bzp']} | {p['mamy']} | {pct if pct is not None else '-'} | {state} |")
    lines.append("")
    missing = [(n, p["bzp"]) for n, p in rows if not p["zbieramy"] and n not in ("brak",)][:10]
    if missing:
        lines += [f"Nie zbieramy jeszcze: {', '.join(f'{n} ({c})' for n, c in missing)} - "
                  f"razem {cov['niezbierane_procent']}% przetargów z BZP z podanym adresem.", ""]
    return lines
