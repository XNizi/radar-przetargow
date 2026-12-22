"""Łączenie dubli: jeden przetarg = jeden wpis, niezależnie od tego, w ilu źródłach się pojawił.

Ten sam przetarg często mamy 2-4 razy: ogłoszenie w BZP, ta sama sprawa na platformie
(platformazakupowa, e-Zamówienia, Logintrade...), a czasem jeszcze w TED.
Surowe ogłoszenia zostają nietknięte w notices/, a tu budujemy widok "przetargi" -> views/przetargi.jsonl.gz.

Jak łączymy (od najpewniejszego):
1. numer ogłoszenia BZP (2026/BZP 00608185) - BZP, e-Zamówienia, FINN, Josephine...
2. identyfikator postępowania e-Zamówień (ocds-148610-...) - BZP <-> e-Zamówienia
3. adres postępowania z ogłoszenia BZP wskazujący konkretny przetarg na platformie (coverage.expected_id)
4. przybliżenie: ten sam zamawiający + bardzo podobny tytuł (+ zgodny termin, jeśli oba go mają)
Wpis główny wybieramy wg pewności źródła: BZP > e-Zamówienia > platformy > TED > Baza Konk.
"""
import gzip
import json
import re
from collections import defaultdict
from datetime import date, timedelta

from .coverage import _norm, expected_id, same_buyer, same_title
from .match import Matcher

PRIORITY = ["bzp", "ezamowienia", "platformazakupowa", "ezamawiajacy", "logintrade", "eb2b", "josephine",
            "sidas", "finn", "pzp", "asystent", "ted", "bk"]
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
        self.bzp: dict[str, set] = {}       # tytuły ogłoszeń BZP w grupie: dwa różne = dwa różne przetargi
        self.sigs: dict[str, dict] = {}     # źródło -> sygnatury spraw (DZP/TP/108/2026) w grupie

    def compatible(self, a, b, strict: bool = True) -> bool:
        """strict=False: dla par z modelu - termin mógł zostać przedłużony, a liczby w tytule model już ocenił."""
        ra, rb = self.find(a), self.find(b)
        if self.two_notices(a, b):
            return False
        da, db = self.deadlines.get(ra, set()), self.deadlines.get(rb, set())
        if strict and da and db and da != db:
            return False
        na, nb = self.numbers.get(ra, set()), self.numbers.get(rb, set())
        if strict and _nums_conflict(na, nb):
            return False  # np. "20/2026" i "22/2026" nie mogą trafić do jednej grupy przez wspólny BZP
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

    def two_notices(self, a, b) -> bool:
        x, y = self.bzp.get(self.find(a), set()), self.bzp.get(self.find(b), set())
        return bool(x and y and not x & y)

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
            self.bzp[ra] = self.bzp.get(ra, set()) | self.bzp.pop(rb, set())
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
_REAL = r"(nieruchomo|dzia[łl][ek]|lokal|grunt|pomieszcz|powierzchni|teren|hal[iaę]|gara[żz]|budynk|obwod|obiekt|pawilon|kiosk|sto[łl][óo]wk|bufet)"
_NOT_PURCHASE = re.compile(
    r"^[^,;]{0,60}\bsprzeda[żz]y? (nieruchomo|dzia[łl]k|lokal|samochod|pojazd|sk[łl]adnik|drewna|mienia|[śs]rodk\w* trwa[łl]|z[łl]omu)|"
    r"przetarg\w* (ustn|na sprzeda[żz]|na najem)|przetarg\w* pisemn\w*.{0,40}na (sprzeda[żz]|najem|dzier[żz]aw)|"
    r"^[^,;]{0,60}\b(dzier[żz]aw\w*|(?<!wy)najem\w*|najmu|oddani[ae] w (najem|dzier[żz]aw\w*|u[żz]yczenie)) (\w+ ){0,2}?" + _REAL + r"|"
    r"w trybie bezprzetargowym|\bzbyci[ae] (nieruchomo|mienia|udzia)", re.I)
_YEAR = re.compile(r"\b(20[12]\d)\b")


def relevant(r: dict, today: date) -> bool:
    """Do widoku bierzemy ogłoszenia o nowych zakupach (bez wyników, zmian, unieważnień,
    sprzedaży i dzierżawy nieruchomości)."""
    if r.get("kind") != "nowe":
        return False
    title = r.get("title") or ""
    return not _NOT_PURCHASE.search(title)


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


def _closed(m: dict) -> bool:
    """Platforma sama mówi, że składanie ofert się skończyło (dziś podaje to eB2B)."""
    return bool((m.get("ext") or {}).get("zakonczone"))


def latest_deadline(members: list[dict]) -> str | None:
    """Najpóźniejszy termin z całej grupy: zamawiający przedłuża go na platformie, a w ogłoszeniu BZP zostaje stary.
    Przy tym samym dniu wybieramy wpis z godziną (TED podaje samą datę)."""
    members = [m for m in members if not _closed(m)]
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
    o = {m["deadline"][:10] for m in members if m.get("deadline") and not _closed(m)} - {(shown or "")[:10]}
    return max(o) if o else None


_TITLE_DEADLINE = re.compile(r"termin\w*(?:\s+[a-ząćęłńóśźż]+){0,3}\s*:?\s*(?:do\s+)?(?:dnia\s+)?"
                             r"(\d{1,2})[.\-/](\d{1,2})[.\-/](20\d\d)", re.I)


def title_deadline(title: str | None) -> str | None:
    """Gdy źródło nie podało terminu, bywa on w tytule: '... Termin składania ofert: 01.12.2026 r.'"""
    m = _TITLE_DEADLINE.search(title or "")
    if not m:
        return None
    try:
        return date(int(m[3]), int(m[2]), int(m[1])).isoformat()
    except ValueError:
        return None


def _current(members, deadline, today: date) -> bool:
    """Czy przetarg jest "na teraz": termin ofert w przyszłości; bez terminu - świeża publikacja."""
    t = today.isoformat()
    if deadline:
        return deadline[:10] >= t
    if any(map(_closed, members)):
        return False
    years = [int(y) for m in members for y in _YEAR.findall(m.get("title") or "")]
    if years and max(years) < today.year:
        return False  # "... w 2024 r." bez terminu - stara sprawa
    recent = (today - timedelta(days=30)).isoformat()
    tomorrow = (today + timedelta(days=1)).isoformat()
    pub = min((m["published"] for m in members if re.match(r"\d{4}-\d{2}-\d{2}", m.get("published") or "")
               and m["published"][:10] <= tomorrow), default=None)
    return bool(pub) and pub[:10] >= recent


def _stems(title: str) -> list[str]:
    """Słowa tytułu bez sygnatury; skróty zostają ("dok.", "proj."), bo porównujemy początki słów."""
    return list(dict.fromkeys(w for w in _norm(" ".join(_core_words(title or "")) or title or "").split()
                              if len(w) >= 3 and not w.isdigit()))


def abbrev_sim(a: str, b: str, skip: str = "") -> tuple[float, float, int]:
    """Jaka część słów krótszego i dłuższego tytułu ma odpowiednik w drugim (i ile słów ma krótszy). "Wyk. dok. proj." ~ "Wykonanie dokumentacji
    projektowej"; literówki i odmiana ("wzory"/"wzorów") też przechodzą, bo liczy się wspólny początek.
    skip = nazwa zamawiającego: jej słowa niczego nie dowodzą (wszystkie przetargi szpitala mają "szpital")."""
    no = {w[:5] for w in _norm(skip).split() if len(w) >= 4}
    x, y = sorted(([w for w in _stems(t) if w[:5] not in no] for t in (a, b)), key=len)
    if len(x) < 2:
        return 0.0, 0.0, len(x)

    def hit(w, other):
        return any(v.startswith(w[:5]) or w.startswith(v) for v in other)
    return sum(hit(w, y) for w in x) / len(x), sum(hit(w, x) for w in y) / len(y), len(x)


def _tenant_links(recs: list[dict], dsu, seen: set | None = None) -> int:
    """BZP -> wpis na platformie tego samego zamawiającego (ten sam host albo - na platformazakupowa.pl - ta sama
    nazwa). Łączymy tylko jednoznaczną parę: ten sam termin i większość słów albo prawie ten sam tytuł.
    seen zbiera ogłoszenia BZP, które na platformie na pewno są, także gdy nie wiadomo, który z dwóch podobnych
    wpisów jest właściwy (do pomiaru pokrycia)."""
    from urllib.parse import urlparse
    host = lambda u: (urlparse(u or "").hostname or "").lower().removeprefix("www.")
    by_host, by_stem = defaultdict(list), defaultdict(list)
    for r in recs:
        if r["source"] in ("bzp", "ted", "bk", "ezamowienia"):
            continue
        if r["source"] == "platformazakupowa":
            for w in {w[:5] for w in _stems(r.get("title"))}:
                by_stem[w].append(r)
        else:
            by_host[host(r.get("url"))].append(r)
    src_of = defaultdict(set)
    for r in recs:
        src_of[dsu.find(r["id"])].add(r["source"])
    pairs = []
    for r in recs:
        u = (r.get("ext") or {}).get("platform_url") if r["source"] == "bzp" else None
        h = host(u)
        if not h:
            continue
        day = (r.get("deadline") or "")[:10]
        if h == "platformazakupowa.pl":
            # kandydaci mają wspólne co najmniej 2 rzadsze słowa tytułu
            hits = defaultdict(int)
            pool = {}
            for w in {w[:5] for w in _stems(r.get("title"))}:
                if len(by_stem.get(w, ())) <= 400:
                    for c in by_stem.get(w, ()):
                        hits[c["id"]] += 1
                        pool[c["id"]] = c
            cand = [pool[i] for i, k in hits.items() if k >= 2]
        else:
            cand = by_host.get(h, [])
        if not cand:
            continue
        done = cand[0]["source"] in src_of[dsu.find(r["id"])]
        if done:
            if seen is not None:
                seen.add(r["id"])
            continue
        for c in cand:
            s, back, words = abbrev_sim(r.get("title"), c.get("title"), r.get("buyer") or "")
            cd = c.get("deadline") or ""
            same = bool(day) and cd[:10] == day
            equal = _norm(r.get("title") or "") == _norm(c.get("title") or "")
            # ta sama godzina terminu: wystarczy 65% słów; sam dzień: 80%; inny termin (przedłużony): prawie to samo
            good = s >= 0.65 if same and cd[:16] == r["deadline"][:16] else s >= 0.8 if same else \
                (s >= 0.8 and back >= 0.6 and words >= 3)
            if h == "platformazakupowa.pl" and good and not same_buyer(r.get("buyer") or "", c.get("buyer") or ""):
                # ogłasza urząd miasta, a zamawia np. MOPS: bez zgodnej nazwy żądamy prawie identycznego tytułu i godziny
                good = same and cd[:16] == r["deadline"][:16] and s >= 0.9 and back >= 0.7 and words >= 5
                equal = equal and good
            if (good or (equal and (same or not cd))) and not _part_conflict(r.get("title"), c.get("title")):
                if seen is not None:
                    seen.add(r["id"])
                if "bzp" in src_of[dsu.find(c["id"])]:
                    continue  # ten wpis ma już swoje ogłoszenie w BZP (BZP bywa publikowane dwa razy)
                pairs.append((max(s, float(equal)) + (0.3 if same else 0) + (0.05 if same and cd == r["deadline"] else 0), r["id"], c["id"]))
    best = defaultdict(list)
    for p, a, b in pairs:
        best[a].append(p)
        best[b].append(p)
    n = 0
    for p, a, b in sorted(pairs, reverse=True):
        if any(best[x].count(p) > 1 for x in (a, b)):
            continue  # dwa jednakowo podobne przetargi jednego zamawiającego - nie zgadujemy
        if any(o > p - 0.15 for x in (a, b) for o in best[x] if o != p):
            continue
        if dsu.find(a) != dsu.find(b) and not dsu.two_notices(a, b):
            dsu.union(a, b)
            n += 1
    return n


_PART = re.compile(r"(?:cz[ęe][śs][ćc]|cz\.|etap|pakiet|zadanie|nr)\s*(?:nr\s*)?([ivx]+|\d+)\b", re.I)


def _part_conflict(a: str | None, b: str | None) -> bool:
    """"Część 1" i "część 2" (albo etap, pakiet, nr) to różne postępowania."""
    x, y = ({v.lower() for v in _PART.findall(t or "")} for t in (a, b))
    return bool(x and y and not x & y)


def build(store, log=print, today: date | None = None, fuzzy_days: int = 60) -> dict:
    today = today or date.today()
    recs = [rec for _, rec in store._index.values() if relevant(rec, today)]
    by_id = {r["id"]: r for r in recs}
    dsu = _DSU()
    for r in recs:
        dsu.find(r["id"])
        if r.get("deadline"):
            dsu.deadlines[r["id"]] = {r["deadline"][:10]}
        if r["source"] == "bzp":
            dsu.bzp[r["id"]] = {_norm(r.get("title") or "")}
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
    # TED: sprostowanie to nowe ogłoszenie z nowym numerem, ale z tym samym identyfikatorem postępowania
    ted: dict[str, str] = {}
    for r in recs:
        proc = (r.get("ext") or {}).get("procedure") if r["source"] == "ted" else None
        if proc and dsu.find(ted.setdefault(proc, r["id"])) != dsu.find(r["id"]):
            dsu.union(ted[proc], r["id"])
            hard += 1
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

    # 3b. BZP podaje, u kogo na platformie szukać - w obrębie jednego zamawiającego wystarczy słabsze podobieństwo
    seen: set[str] = set()
    tenant = _tenant_links(recs, dsu, seen)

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
            "bzp": next((k for k in map(_bzp_no, members) if k), None),
            "aktualny": _current(members, max(filter(None, (deadline, other_deadline(members, deadline))), default=None), today),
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
             "laczen": {"numer_bzp_lub_ocds": hard, "adres_platformy": linked, "zamawiajacy_platformy": tenant, "model": modeled, "reguly": fuzzy},
             "watpliwych_par": len(doubt), "na_platformie": sorted(seen)}
    store.save_state("dedupe", stats)
    log(f"dedupe: {len(recs)} ogłoszeń -> {len(out)} przetargów ({multi} z kilku źródeł), "
        f"aktualnych {stats['aktualnych']}; {stats['laczen']}")
    return stats
