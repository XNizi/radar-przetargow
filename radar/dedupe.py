"""Łączenie dubli: jeden przetarg = jeden wpis, niezależnie od tego, w ilu źródłach się pojawił.

Ten sam przetarg często mamy 2-4 razy: ogłoszenie w BZP, ta sama sprawa na platformie
(platformazakupowa, e-Zamówienia, Logintrade...), czasem w TED i jeszcze wpis na BIP-ie jednostki.
Surowe ogłoszenia zostają nietknięte w notices/, a tu budujemy widok "przetargi" -> views/przetargi.jsonl.gz.

Jak łączymy (od najpewniejszego):
1. numer ogłoszenia BZP (2026/BZP 00608185) - BZP, e-Zamówienia, FINN, Josephine...
2. identyfikator postępowania e-Zamówień (ocds-148610-...) - BZP <-> e-Zamówienia
3. adres postępowania z ogłoszenia BZP wskazujący konkretny przetarg na platformie (coverage.expected_id)
4. przybliżenie: ten sam zamawiający + bardzo podobny tytuł (+ zgodny termin, jeśli oba go mają)
Wpis główny wybieramy wg pewności źródła: BZP > e-Zamówienia > platformy > TED > Baza Konk. > BIP.
"""
import gzip
import json
import re
from collections import defaultdict
from datetime import date, timedelta

from .coverage import _norm, _tokens, expected_id, same_buyer, same_title
from .match import Matcher

PRIORITY = ["bzp", "ezamowienia", "platformazakupowa", "ezamawiajacy", "logintrade", "eb2b", "josephine",
            "sidas", "finn", "pzp", "asystent", "ted", "bk", "bip-govpl", "bip-ssdip", "bip-www"]
_BZP_NO = re.compile(r"(20\d\d)\s*/\s*BZP\s*0*(\d{5,9})", re.I)
_OCDS = re.compile(r"ocds-148610-[0-9a-f-]{36}")


class _DSU:
    """Zbiory rozłączne + pilnowanie, żeby nie skleić grup z różnymi terminami składania ofert
    (łączenie przechodnie: A~B i B~C nie może zrobić A~C, gdy A i C mają inne terminy)."""

    def __init__(self):
        self.p = {}
        self.deadlines: dict[str, set] = {}
        self.numbers: dict[str, set] = {}   # zbiory liczb z tytułów (numery spraw, lata, części)
        self.years: dict[str, set] = {}     # lata terminu/publikacji członków grupy
        self.sigs: dict[str, dict] = {}     # źródło -> sygnatury spraw (DZP/TP/108/2026) w grupie

    def compatible(self, a, b, strict: bool = True) -> bool:
        """strict=False: dla par z modelu - termin mógł zostać przedłużony, a liczby w tytule model już ocenił."""
        ra, rb = self.find(a), self.find(b)
        da, db = self.deadlines.get(ra, set()), self.deadlines.get(rb, set())
        if strict and da and db and da != db:
            return False
        na, nb = self.numbers.get(ra, set()), self.numbers.get(rb, set())
        if strict and _nums_conflict(na, nb):
            return False  # np. BIP "20/2026" i BIP "22/2026" nie mogą trafić do jednej grupy przez wspólny BZP
        # tytuł z rokiem 2024 nie może dołączyć do przetargu z terminem/publikacją w 2026
        ya, yb = self.years.get(ra, set()), self.years.get(rb, set())
        if not strict and da & db:
            ya = yb = set()  # ten sam dzień terminu: rok w tytule ("szkody z 2024 r.") niczego nie wyklucza
        # rok w tytule liczymy tylko od 2015 ("Orlik 2012" to nazwa obiektu), a blokujemy dopiero,
        # gdy jest starszy o 2+ lata od terminu/publikacji (sygnatura "2026" przy terminie w 2027 jest OK)
        ta = {int(y) for y in na if y.isdigit() and len(y) == 4 and "2015" <= y <= "2039"}
        tb = {int(y) for y in nb if y.isdigit() and len(y) == 4 and "2015" <= y <= "2039"}
        if (ta and yb and max(ta) < min(yb) - 1) or (tb and ya and max(tb) < min(ya) - 1):
            return False
        sa, sb = self.sigs.get(ra, {}), self.sigs.get(rb, {})
        for src in set(sa) & set(sb):
            if sa[src] and sb[src] and sa[src] != sb[src]:
                return False  # dwie różne sygnatury z tej samej platformy = dwa różne postępowania
        return True

    def find(self, x):
        self.p.setdefault(x, x)
        while self.p[x] != x:
            self.p[x] = self.p[self.p[x]]
            x = self.p[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra
            self.deadlines[ra] = self.deadlines.get(ra, set()) | self.deadlines.pop(rb, set())
            self.numbers[ra] = self.numbers.get(ra, set()) | self.numbers.pop(rb, set())
            self.years[ra] = self.years.get(ra, set()) | self.years.pop(rb, set())
            merged = dict(self.sigs.get(ra, {}))
            for src, v in self.sigs.pop(rb, {}).items():
                merged[src] = merged.get(src, set()) | v
            self.sigs[ra] = merged


def _bzp_no(r: dict) -> str | None:
    ext = r.get("ext") or {}
    for v in (ext.get("bzpNumber"), ext.get("bzp"), ext.get("noticeNumber"), r.get("title")):
        m = _BZP_NO.search(v or "") if isinstance(v, str) else None
        if m:
            return f"{m.group(1)}/BZP{int(m.group(2)):08d}"
    return None


def _ocds(r: dict) -> str | None:
    ext = r.get("ext") or {}
    for v in (ext.get("tenderId"), r.get("id")):
        m = _OCDS.search(v or "")
        if m:
            return m.group(0)
    return None


# sprzedaż / dzierżawa / oddanie w najem majątku jednostki - to nie są zakupy
_NOT_PURCHASE = re.compile(r"sprzeda[żz]y? (nieruchomo|dzia[łl]k|lokal|samochod|pojazd|sk[łl]adnik|drewna|mienia)|"
                           r"przetarg\w* (ustn|na sprzeda[żz]|na dzier[żz]aw|na najem)|dzier[żz]aw|zbyci[ae]|licytac|"
                           r"oddani[ae] w (najem|u[żz]yczenie)|najem (lokal|nieruchomo|pomieszcz|grunt|powierzchni|dzia[łl]k)|"
                           r"na najem (lokal|pomieszcz|powierzchni)|przetarg\w* pisemn\w*.{0,40}na sprzeda[żz]|"
                           r"na najem,? na okres|w trybie bezprzetargowym|sprzeda[żz]y? .{0,40}(mienia|majątku)", re.I)
_YEAR = re.compile(r"\b(20[12]\d)\b")


def relevant(r: dict, today: date) -> bool:
    """Do widoku bierzemy ogłoszenia o nowych zakupach (bez wyników, zmian, unieważnień,
    sprzedaży i dzierżawy nieruchomości; z BIP-ów tylko pozycje przechodzące filtr śmieci)."""
    if r.get("kind") != "nowe":
        return False
    title = r.get("title") or ""
    if _NOT_PURCHASE.search(title):
        return False
    if r["source"].startswith("bip-"):
        from .sources.generic import clean_item_title
        return bool(clean_item_title(title))
    return True


_NUM = re.compile(r"\d+|\b[ivx]{1,4}\b", re.I)


def _numbers(title) -> frozenset:
    """Liczby i numery rzymskie z tytułu, bez numeru sprawy na początku (ZP.271.5.2026, EZ/644/406/26)
    i bez sygnatur w nawiasach na końcu."""
    t = re.sub(r"\([^)]*\d[^)]*\)\s*$", "", title or "")
    return frozenset(x.lower() for x in _NUM.findall(" ".join(_core_words(t))))


def _nums_conflict(a: set, b: set) -> bool:
    """Konflikt tylko gdy obie strony mają liczby i żadna nie zawiera się w drugiej."""
    return bool(a and b and not (a <= b or b <= a))


def _core_words(title: str) -> list[str]:
    """Słowa tytułu bez numeru sprawy na początku ("ez 644 406 26 dostawy bielizny" -> "dostawy bielizny")."""
    w = _norm(title).split()
    i = 0
    while i < len(w) and i < 8 and (any(c.isdigit() for c in w[i]) or len(w[i]) <= 3):
        i += 1
    return w[i:]


def _same_title_strict(a: str, b: str) -> bool:
    """Jak same_title, ale "jeden tytuł zawiera drugi" tylko przy podobnej długości -
    "Wywóz odpadów" nie może połknąć "Wywóz odpadów z targowisk miejskich"."""
    ca, cb = " ".join(_core_words(a)), " ".join(_core_words(b))  # bez sygnatur na początku
    if not same_title(ca, cb):
        return False
    na, nb = ca, cb
    if na in nb or nb in na:
        return min(len(na), len(nb)) / max(len(na), len(nb), 1) >= 0.75
    return True


def _signature(r: dict) -> str | None:
    """Sygnatura sprawy z początku tytułu albo z pola numer (np. DZP/TP/108/2026, 530/2026/PN/DZP)."""
    num = (r.get("ext") or {}).get("numer") or (r.get("ext") or {}).get("znak")
    if num and re.search(r"\d", num):
        return re.sub(r"\s+", "", num).upper()
    m = re.match(r"\s*([A-Za-z]*[\w.\-]*[/.][\w.\-/]*\d[\w.\-/]*)\s", r.get("title") or "")
    return m.group(1).upper() if m and re.search(r"\d", m.group(1)) else None


def _words_conflict(a: str, b: str) -> bool:
    """Każdy tytuł ma choć jedno własne, znaczące słowo, którego nie ma w drugim -> różne przedmioty."""
    wa = {w for w in _core_words(a) if len(w) >= 4 and not w.isdigit()}
    wb = {w for w in _core_words(b) if len(w) >= 4 and not w.isdigit()}
    oa, ob = wa - wb, wb - wa
    # drobne różnice odmiany ("okresowych") traktujemy łagodnie: konflikt, gdy oba mają unikalne słowa
    return bool(oa and ob)


def _exact_title(a: dict, b: dict) -> bool:
    """Identyczny tytuł po normalizacji (z numerami, bez skracania), min. 25 znaków."""
    na = re.sub(r"\s*\([^)]*\)\s*$", "", _norm(a.get("title") or ""))
    nb = re.sub(r"\s*\([^)]*\)\s*$", "", _norm(b.get("title") or ""))
    return len(na) >= 25 and na == nb


def _nip(v) -> str | None:
    """Tylko poprawny 10-cyfrowy NIP (REGON i śmieci w tym polu ignorujemy)."""
    d = re.sub(r"\D", "", v or "")
    return d if len(d) == 10 else None


# BZP podaje kody TERC (PL22 = pomorskie), TED kody NUTS (PL22 = śląskie) - bez źródła nie da się ich odróżnić
_TERC = {"02": "dolnośląskie", "04": "kujawsko-pomorskie", "06": "lubelskie", "08": "lubuskie", "10": "łódzkie",
         "12": "małopolskie", "14": "mazowieckie", "16": "opolskie", "18": "podkarpackie", "20": "podlaskie",
         "22": "pomorskie", "24": "śląskie", "26": "świętokrzyskie", "28": "warmińsko-mazurskie",
         "30": "wielkopolskie", "32": "zachodniopomorskie"}
_NUTS = {"21": "małopolskie", "22": "śląskie", "41": "wielkopolskie", "42": "zachodniopomorskie", "43": "lubuskie",
         "51": "dolnośląskie", "52": "opolskie", "61": "kujawsko-pomorskie", "62": "warmińsko-mazurskie",
         "63": "pomorskie", "71": "łódzkie", "72": "świętokrzyskie", "81": "lubelskie", "82": "podkarpackie",
         "84": "podlaskie", "91": "mazowieckie", "92": "mazowieckie"}


def province_name(r: dict) -> str | None:
    """Województwo słownie, niezależnie od tego, jak zapisało je źródło."""
    v = (r.get("province") or "").strip()
    m = re.fullmatch(r"PL(\d\d|ZZ|)\w*", v)
    if m:
        return (_NUTS if r.get("source") == "ted" else _TERC).get(m.group(1))
    v = v.lower()
    return v if v in _TERC.values() else None


def latest_deadline(members: list[dict]) -> str | None:
    """Najpóźniejszy termin z całej grupy: zamawiający przedłuża go na platformie, a w ogłoszeniu BZP zostaje stary.
    Przy tym samym dniu wybieramy wpis z godziną (TED podaje samą datę)."""
    ds = [m["deadline"].replace(" ", "T") for m in members if m.get("deadline")]
    if not ds:
        return None
    day = max(d[:10] for d in ds)
    official = [m["deadline"][:10] for m in members if m.get("deadline") and m.get("source") in ("bzp", "ted")]
    if official:
        # przesunięcie o ponad 30 dni jest podejrzane (eB2B podaje czasem koniec etapu, nie termin ofert) -
        # bezpieczniej pokazać termin z ogłoszenia; drugi termin i tak trafia do pola termin_inny
        top = max(official)
        if (date.fromisoformat(day) - date.fromisoformat(top)).days > 30:
            day = top
    same = [d for d in ds if d[:10] == day]
    timed = [d for d in same if len(d) >= 16 and d[11:16] != "00:00"]
    return max(timed) if timed else same[0]


def other_deadline(members: list[dict], shown: str | None) -> str | None:
    """Inny dzień terminu podany przez któreś źródło (najpóźniejszy z pozostałych) - do sprawdzenia przed ofertą."""
    o = {m["deadline"][:10] for m in members if m.get("deadline")} - {(shown or "")[:10]}
    return max(o) if o else None


def _site(r: dict) -> str:
    """Strona jednego zamawiającego. Na portalach wspólnych (gov.pl/web/<jednostka>, abip.pl/<jednostka>)
    sam host to tysiące jednostek, więc dokładamy pierwszy człon ścieżki."""
    from urllib.parse import urlparse
    p = urlparse(r.get("url") or "")
    h = (p.hostname or "").lower()
    parts = [x for x in p.path.split("/") if x]
    if h in ("www.gov.pl", "gov.pl", "samorzad.gov.pl"):
        return h + "/" + "/".join(parts[1:2])
    if h in ("www.biuletyn.abip.pl", "biuletyn.abip.pl"):
        return h + "/" + "/".join(parts[:1])
    return h


_TITLE_DEADLINE = re.compile(r"termin\w*(?:\s+[a-ząćęłńóśźż]+){0,3}\s*:?\s*(?:do\s+)?(?:dnia\s+)?"
                             r"(\d{1,2})[.\-/](\d{1,2})[.\-/](20\d\d)", re.I)


def title_deadline(title: str | None) -> str | None:
    """BIP-y bez pola z terminem często mają go w tytule: '... Termin składania ofert: 01.12.2026 r.'"""
    m = _TITLE_DEADLINE.search(title or "")
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
    except ValueError:
        return None


def _current(members, deadline, today: date, site_first: dict) -> bool:
    """Czy przetarg jest "na teraz": termin ofert w przyszłości; bez terminu - świeża publikacja;
    bez żadnej daty - pozycja, która pojawiła się na BIP-ie PO pierwszym skanie tej strony (w ost. 7 dniach)."""
    t = today.isoformat()
    if deadline:
        return deadline[:10] >= t
    years = [int(y) for m in members for y in _YEAR.findall(m.get("title") or "")]
    if years and max(years) < today.year:
        return False  # "... w 2024 r." bez terminu - stara sprawa
    recent = (today - timedelta(days=30)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    pub = min((m["published"] for m in members if re.match(r"\d{4}-\d{2}-\d{2}", m.get("published") or "")
               and m["published"][:10] <= tomorrow), default=None)
    if pub:
        return pub[:10] >= recent
    week = (today - timedelta(days=7)).isoformat()
    for m in members:
        fs = (m.get("first_seen") or "")[:10]
        if (m.get("ext") or {}).get("baseline") or fs < week:
            continue
        # pozycja zebrana przy pierwszej wizycie na stronie to nie "nowość", tylko stan wyjściowy
        if fs > site_first.get(_site(m), "9999"):
            return True
    return False


# BIP-y wyłączone 22.12.2026 (dane za bardzo pomieszane). Stare wpisy zostają w bazie, ale nie trafiają na żadną listę.
# Włączenie z powrotem: BIP_ON = True tutaj i ALL w __main__.py.
BIP_ON = False


def build(store, log=print, today: date | None = None, fuzzy_days: int = 60) -> dict:
    today = today or date.today()
    recs = [rec for _, rec in store._index.values()
            if relevant(rec, today) and (BIP_ON or not rec["source"].startswith("bip-"))]
    by_id = {r["id"]: r for r in recs}
    dsu = _DSU()
    for r in recs:
        dsu.find(r["id"])
        if r.get("deadline"):
            dsu.deadlines[r["id"]] = {r["deadline"][:10]}
        nums = _numbers(r.get("title"))
        if nums:
            dsu.numbers[r["id"]] = set(nums)
        sig = _signature(r)
        if sig:
            dsu.sigs[r["id"]] = {r["source"]: {sig}}
        yrs = {int(v[:4]) for v in (r.get("deadline"), r.get("published")) if v and re.match(r"20\d\d-", v)}
        if yrs:
            dsu.years[r["id"]] = yrs

    # 1-2. twarde klucze
    keyed: dict[str, list[str]] = defaultdict(list)
    for r in recs:
        eb = re.match(r"eb2b:[^:]+:(\d+)$", r["id"])
        for k in (_bzp_no(r), _ocds(r), f"eb2b#{eb.group(1)}" if eb else None):
            if k:
                keyed[k].append(r["id"])
    hard = 0
    for ids in keyed.values():
        for other in ids[1:]:
            if dsu.find(ids[0]) != dsu.find(other) and dsu.compatible(ids[0], other):
                dsu.union(ids[0], other)
                hard += 1

    # 3. adres postępowania z BZP -> rekord platformy
    linked = 0
    for r in recs:
        if r["source"] != "bzp":
            continue
        eid = expected_id((r.get("ext") or {}).get("platform_url") or "", r)
        # adres postępowania z BZP jest pewny - łączymy nawet przy innym terminie (np. przedłużonym na platformie)
        if eid and eid in by_id and dsu.find(eid) != dsu.find(r["id"]):
            dsu.union(r["id"], eid)
            linked += 1

    # 4. model (radar/match.py): te same przetargi zapisane inaczej, także z terminem przedłużonym na platformie
    since = (today - timedelta(days=fuzzy_days)).isoformat()
    pool = [r for r in recs if (r.get("published") or r.get("first_seen") or "")[:10] >= since
            or (r.get("deadline") or "")[:10] >= today.isoformat()]
    modeled, doubt = 0, []
    matcher = Matcher(recs)
    if matcher.model:
        sure, doubt = matcher.links([r["id"] for r in pool], matcher.model["prog"], matcher.model["margines"],
                                      group=dsu.find, threshold_same=matcher.model["prog_ten_sam_termin"])
        for _, a, b in sure:
            if dsu.find(a) != dsu.find(b) and dsu.compatible(a, b, strict=False):
                dsu.union(a, b)
                modeled += 1

    # 5. reguły: identyczne tytuły itp. (zostają jako uzupełnienie modelu)
    blocks: dict[str, list[dict]] = defaultdict(list)
    for r in pool:
        words = _core_words(r.get("title") or "")
        if len(" ".join(words)) < 15:
            continue
        head = " ".join(words[:3])
        if r.get("deadline"):
            # termin + początek tytułu: małe bloki nawet w dni, gdy kończy się 1000+ przetargów
            blocks["d:" + r["deadline"][:10] + ":" + " ".join(words[:2])].append(r)
        blocks["t:" + head].append(r)
    fuzzy = 0
    for group in blocks.values():
        if len(group) < 2 or len(group) > 600:
            continue
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a["source"] == b["source"]:
                    continue  # w obrębie jednego źródła dubli przybliżeniem nie łączymy (różne części, lata, szkoły)
                if (a["source"].startswith("bip-") or b["source"].startswith("bip-")) and not _exact_title(a, b):
                    continue  # BIP-y mają wiele podobnych spraw jednego urzędu - z BIP-em łączymy tylko identyczny tytuł
                if _words_conflict(a.get("title") or "", b.get("title") or ""):
                    continue  # "artykułów gospodarczych" vs "artykułów łazienkowych", "Gminy Pokój" vs "Gminy Modliborzyce"
                if _nums_conflict(set(_numbers(a.get("title"))), set(_numbers(b.get("title")))):
                    continue  # "SP1" vs "SP2", "2024" vs "2025", "etap II" vs "III" - różne sprawy
                if not dsu.compatible(a["id"], b["id"]):
                    continue
                if dsu.find(a["id"]) == dsu.find(b["id"]):
                    continue
                if a.get("deadline") and b.get("deadline") and a["deadline"][:10] != b["deadline"][:10]:
                    continue
                if not _same_title_strict(a.get("title") or "", b.get("title") or ""):
                    continue
                na_, nb_ = _nip(a.get("buyer_nip")), _nip(b.get("buyer_nip"))
                if na_ and nb_ and na_ != nb_:
                    continue
                if a.get("buyer") and b.get("buyer") and not same_buyer(a["buyer"], b["buyer"]):
                    continue
                dsu.union(a["id"], b["id"])
                fuzzy += 1

    site_first: dict[str, str] = {}
    for r in recs:
        if r["source"].startswith("bip-"):
            h, fs = _site(r), (r.get("first_seen") or "")[:10]
            if fs and fs < site_first.get(h, "9999"):
                site_first[h] = fs
    clusters: dict[str, list[dict]] = defaultdict(list)
    for r in recs:
        clusters[dsu.find(r["id"])].append(r)
    rank = {s: i for i, s in enumerate(PRIORITY)}
    out = []
    for members in clusters.values():
        members.sort(key=lambda r: (rank.get(r["source"], 99), r["id"]))
        main = members[0]
        deadline = latest_deadline(members) or \
            next((d for d in (title_deadline(m.get("title")) for m in members) if d), None)
        out.append({
            "id": main["id"], "title": main.get("title"),
            "buyer": next((m["buyer"] for m in members if m.get("buyer")), None),
            "buyer_nip": next((m["buyer_nip"] for m in members if m.get("buyer_nip")), None),
            "province": next((p for p in map(province_name, members) if p), None),
            "cpv": next((m["cpv"] for m in members if m.get("cpv")), None),
            "published": min((m["published"] for m in members if m.get("published")), default=None),
            "deadline": deadline,
            "termin_inny": other_deadline(members, deadline),
            "first_seen": min((m.get("first_seen") or "9") for m in members),
            "baseline": all((m.get("ext") or {}).get("baseline") for m in members),
            "bzp": next((k for k in map(_bzp_no, members) if k), None),
            "aktualny": _current(members, max(filter(None, (deadline, other_deadline(members, deadline))), default=None),
                                 today, site_first),
            "zrodla": [{"source": m["source"], "id": m["id"], "url": m.get("url")} for m in members],
        })
    out.sort(key=lambda t: (t.get("deadline") or "", t["id"]))
    path = store.root / "views" / "przetargi.jsonl.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(t, ensure_ascii=False, sort_keys=True) + "\n" for t in out).encode("utf-8")
    path.write_bytes(gzip.compress(payload, mtime=0))
    multi = sum(1 for t in out if len(t["zrodla"]) > 1)
    stats = {"ogloszen": len(recs), "przetargow": len(out), "zlaczone_z_kilku_zrodel": multi,
             "aktualnych": sum(1 for t in out if t["aktualny"]),
             "laczen": {"numer_bzp_lub_ocds": hard, "adres_platformy": linked, "model": modeled, "reguly": fuzzy},
             "watpliwych_par": len(doubt)}
    store.save_state("dedupe", stats)
    log(f"dedupe: {len(recs)} ogłoszeń -> {len(out)} przetargów ({multi} z kilku źródeł), "
        f"aktualnych {stats['aktualnych']}; {stats['laczen']}")
    return stats
