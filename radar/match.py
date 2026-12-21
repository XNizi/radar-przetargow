"""Czy dwa ogłoszenia to ten sam przetarg? Mały model: cechy z TF-IDF + regresja logistyczna.

Uczenie (skrypt radar/match_train.py, uruchamiany ręcznie) korzysta z par, które znamy NA PEWNO: BZP podaje adres
postępowania na platformie. Przykłady negatywne to najbardziej podobne inne wpisy z tej samej platformy.
Tutaj jest tylko liczenie wyniku - czysty Python, bez dodatkowych bibliotek. Wagi: radar/match_model.json.
"""
import html
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from .coverage import _norm

MODEL = Path(__file__).with_name("match_model.json")
_ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10"}
_SIG = re.compile(r"\b(?=[\w./-]*\d)(?=[\w./-]*[A-Za-z])?[\w-]+(?:[./][\w-]+){2,}\b")
_LEAD = re.compile(r"^\W*(?:nr|znak|sprawa|spr|sygn\w*)?\W*(?:(?=\S*\d)\S+\s+){1,3}")
FEATURES = ["cos", "zawieranie", "ngram", "obcy_min", "obcy_max", "zam_cos", "zam_brak", "nip_rowny", "nip_rozny",
            "termin_ten_sam", "termin_blisko", "termin_daleko", "termin_brak", "godzina_ta_sama",
            "liczby_rozne", "liczby_te_same", "sygnatura", "sygnatury_rozne", "krotki", "identyczny", "cos_x_zam", "cos_x_termin",
            "przedluzony", "przedluzony_x_tytul", "wczesniejszy", "zam_x_termin", "tytul_w_tytule", "przedluzony_pewny"]


def _stem(w: str) -> str:
    return w if w.isdigit() else w[:6]


OFFICIAL = {"bzp", "ted"}


class Doc:
    __slots__ = ("id", "source", "stems", "nums", "sigs", "buyer", "nip", "deadline", "hour", "norm", "grams", "published")

    def __init__(self, r: dict):
        title = " ".join(html.unescape(html.unescape(r.get("title") or "")).split())
        # wszystkie strony BIP traktujemy jak jedno źródło: gmina i jej ośrodek wieszają to samo na dwóch stronach
        self.id, self.source = r["id"], ("bip" if r["source"].startswith("bip-") else r["source"])
        self.published = (r.get("published") or "")[:10] or None
        self.sigs = {re.sub(r"\W", "", s).lower() for s in _SIG.findall(title)} | \
                    {re.sub(r"\W", "", str((r.get("ext") or {}).get(k) or "")).lower() for k in ("numer", "znak")}
        self.sigs = {s for s in self.sigs if len(s) >= 6 and sum(c.isdigit() for c in s) >= 3
                     and not re.fullmatch(r"\d{1,2}\d{1,2}20\d\d|20\d{6}", s)}
        # sygnatura na początku tytułu ("RI.271.58.2026 Dostawa...") nie jest treścią
        body = _SIG.sub(" ", title)
        if len(body.split()) < 3:
            body = title
        words = [_ROMAN.get(w, w) for w in _norm(body).split()]
        self.norm = " ".join(words)
        self.nums = {w.lstrip("0") or "0" for w in words if w.isdigit() and not re.fullmatch(r"20[12]\d", w)}
        self.stems = Counter(_stem(w) for w in words if len(w) >= 2)
        t = self.norm.replace(" ", "")
        self.grams = {t[i:i + 4] for i in range(max(0, len(t) - 3))}
        self.buyer = {_stem(w) for w in (_norm(r.get("buyer") or "") + " " + _norm(r.get("city") or "")).split() if len(w) >= 3}
        n = re.sub(r"\D", "", str(r.get("buyer_nip") or ""))
        self.nip = n if len(n) == 10 else None
        d = (r.get("deadline") or "").replace(" ", "T")
        self.deadline = d[:10] or None
        self.hour = d[11:16] if len(d) >= 16 and d[11:16] != "00:00" else None


class Matcher:
    """IDF liczymy z całej bazy przy każdym uruchomieniu, więc rzadkość słów jest zawsze aktualna."""

    def __init__(self, recs: list[dict], model: dict | None = None):
        self.docs = {r["id"]: Doc(r) for r in recs}
        n = len(self.docs) or 1
        df, bf = Counter(), Counter()
        for d in self.docs.values():
            df.update(d.stems.keys())
            bf.update(d.buyer)
        self.n = n
        self.idf = {w: math.log((1 + n) / (1 + c)) + 1 for w, c in df.items()}
        self.bidf = {w: math.log((1 + n) / (1 + c)) + 1 for w, c in bf.items()}
        self.top = math.log(1 + n) + 1
        self.df = df
        self.model = model if model is not None else \
            (json.loads(MODEL.read_text(encoding="utf-8")) if MODEL.exists() else None)

    def _w(self, w: str) -> float:
        return self.idf.get(w, self.top)

    def features(self, a: Doc, b: Doc) -> list[float]:
        wa = {w: self._w(w) for w in a.stems}
        wb = {w: self._w(w) for w in b.stems}
        common = wa.keys() & wb.keys()
        dot = sum(wa[w] ** 2 for w in common)
        na, nb = sum(x * x for x in wa.values()), sum(x * x for x in wb.values())
        cos = dot / math.sqrt(na * nb) if na and nb else 0.0
        contain = dot / min(na, nb) if na and nb else 0.0
        ng = 2 * len(a.grams & b.grams) / ((len(a.grams) + len(b.grams)) or 1)
        fa = max((x for w, x in wa.items() if w not in common), default=0) / self.top
        fb = max((x for w, x in wb.items() if w not in common), default=0) / self.top
        ba, bb = a.buyer, b.buyer
        if ba and bb:
            sb = sum(self.bidf[w] ** 2 for w in ba & bb if w in self.bidf)
            zam = sb / math.sqrt(sum(self.bidf.get(w, self.top) ** 2 for w in ba) *
                                 sum(self.bidf.get(w, self.top) ** 2 for w in bb))
        else:
            zam = 0.0
        same = near = far = missing = hour = 0.0
        if a.deadline and b.deadline:
            try:
                diff = abs((datetime.fromisoformat(a.deadline) - datetime.fromisoformat(b.deadline)).days)
            except ValueError:
                diff = 999
            same, near, far = float(diff == 0), float(0 < diff <= 10), float(diff > 10)
            hour = float(diff == 0 and a.hour is not None and a.hour == b.hour)
        else:
            missing = 1.0
        nums_conf = float(bool(a.nums and b.nums and (a.nums - b.nums) and (b.nums - a.nums)))
        nums_same = float(bool(a.nums) and a.nums == b.nums)
        sig = float(bool(a.sigs & b.sigs) or any(x in y or y in x for x in a.sigs for y in b.sigs))
        sig_conf = float(bool(a.sigs and b.sigs) and not sig)
        # ogłoszenie urzędowe (BZP, TED) zostaje ze starym terminem, a na platformie termin bywa przedłużany;
        # odwrotnie - termin na platformie wcześniejszy niż w ogłoszeniu - prawie się nie zdarza
        ext = earl = 0.0
        if a.deadline and b.deadline and a.deadline != b.deadline:
            oa, ob = a.source in OFFICIAL, b.source in OFFICIAL
            if oa != ob:
                off, pl = (a, b) if oa else (b, a)
                ext, earl = float(pl.deadline > off.deadline), float(pl.deadline < off.deadline)
        short = 1 / (1 + min(len(a.stems), len(b.stems)))
        if ext:
            near = far = 0.0  # przedłużenie to nie sprzeczność terminów, ma własne cechy
        ident = float(a.norm == b.norm)
        inside = float(min(len(a.norm), len(b.norm)) >= 20 and (a.norm in b.norm or b.norm in a.norm))
        return [cos, contain, ng, min(fa, fb), max(fa, fb), zam, float(not (ba and bb)),
                float(bool(a.nip and a.nip == b.nip)), float(bool(a.nip and b.nip and a.nip != b.nip)),
                same, near, far, missing, hour, nums_conf, nums_same, sig, sig_conf, short, ident, cos * zam, cos * same,
                ext, ext * ng * zam, earl, zam * same, inside,
                ext * float((inside or ng >= 0.9) and zam >= 0.5)]

    def logit(self, ia: str, ib: str) -> float:
        m = self.model
        x = self.features(self.docs[ia], self.docs[ib])
        return m["bias"] + sum(w * (v - mu) / sd for w, v, mu, sd in zip(m["w"], x, m["mean"], m["std"]))

    def score(self, ia: str, ib: str) -> float:
        """Prawdopodobieństwo (0-1), że to ten sam przetarg."""
        return 1 / (1 + math.exp(-max(-30.0, min(30.0, self.logit(ia, ib)))))

    def candidates(self, ids: list[str] | None = None, k: int = 25, max_df: int = 400) -> dict[str, list[str]]:
        """Kogo z kim warto porównać: wspólne rzadsze słowa tytułu albo ten sam zamawiający i dzień terminu."""
        ids = ids or list(self.docs)
        inv, day = defaultdict(list), defaultdict(list)
        for i in ids:
            d = self.docs[i]
            for w in d.stems:
                if self.df[w] <= max_df:
                    inv[w].append(i)
            if d.deadline:
                for w in d.buyer:
                    if self.bidf[w] > 6:
                        day[d.deadline, w].append(i)
        out = {}
        for i in ids:
            d = self.docs[i]
            acc = Counter()
            for w in d.stems:
                if self.df[w] <= max_df:
                    x = self._w(w) ** 2
                    for j in inv[w]:
                        if j != i and self.docs[j].source != d.source:
                            acc[j] += x
            best = [j for j, _ in acc.most_common(k)]
            if d.deadline:
                extra = {j for w in d.buyer if self.bidf[w] > 6 for j in day.get((d.deadline, w), [])[:60]
                         if self.docs[j].source != d.source}
                best += [j for j in extra if j not in best][:k]
            out[i] = best
        return out

    def extended(self, ia: str, ib: str) -> bool:
        """Ten sam zamawiający i tytuł, a termin na platformie późniejszy niż w BZP/TED = przedłużony termin.
        Przedłużyć można tylko przed upływem starego; wpis opublikowany później to przetarg ogłoszony ponownie."""
        a, b = self.docs[ia], self.docs[ib]
        off, pl = (a, b) if a.source in OFFICIAL else (b, a)
        if not dict(zip(FEATURES, self.features(a, b)))["przedluzony_pewny"] or a.sigs and b.sigs and not a.sigs & b.sigs:
            return False
        return not pl.published or pl.published <= off.deadline

    def other_job(self, ia: str, ib: str) -> bool:
        """Nadzór nad budową, projekt budowy i sama budowa mają prawie ten sam tytuł, a to osobne zlecenia."""
        a, b = self.docs[ia], self.docs[ib]
        if ("nadzor" in a.stems or "nadzor" in b.stems) and not ("nadzor" in a.stems and "nadzor" in b.stems):
            na, nb = a.norm.split()[:6], b.norm.split()[:6]
            return any(w.startswith("nadzor") for w in na + nb)
        doc = lambda d: any(w.startswith("dokumentac") for w in d.norm.split()[:4])
        return doc(a) != doc(b)

    def bip_ok(self, ia: str, ib: str, p: float) -> bool:
        """BIP rzadko podaje termin, a model nie miał z niego pewnych przykładów - tu wymagamy więcej:
        wyższy wynik, ten sam zamawiający (albo ta sama sygnatura / bardzo długi wspólny tytuł) i świeży wpis."""
        a, b = self.docs[ia], self.docs[ib]
        if "bip" not in (a.source, b.source):
            return True
        if p < 0.85:
            return False
        f = dict(zip(FEATURES, self.features(a, b)))
        if not (f["zam_cos"] >= 0.25 or f["sygnatura"] or (f["tytul_w_tytule"] and min(len(a.stems), len(b.stems)) >= 12)):
            return False
        bip, other = (a, b) if a.source == "bip" else (b, a)
        ref = other.deadline or other.published
        if bip.published and ref:
            try:
                days = (datetime.fromisoformat(ref) - datetime.fromisoformat(bip.published)).days
            except ValueError:
                return True
            return days <= 150  # "Ochrona mienia" z 2023 r. to nie tegoroczny przetarg o tej samej nazwie
        return True

    def links(self, ids: list[str], threshold: float, margin: float, blocked=None, group=None,
              threshold_same: float = 0.5) -> tuple[list, list]:
        """Pary do połączenia i pary niepewne.

        Para przechodzi, gdy oba wpisy są dla siebie nawzajem najlepsze w swoim źródle, wynik przekracza próg
        i wyraźnie (o margin w skali logit) wyprzedza drugiego kandydata z tego samego źródła. Remis - np. dwa
        identyczne tytuły jednego szpitala - zostawiamy niepołączony. blocked(a, b) = zakaz (sprzeczne grupy).
        group(id) = już połączone wpisy (eB2B pokazuje przetarg pod dwoma adresami) nie konkurują ze sobą."""
        base = group or (lambda x: x)

        def grp(x):
            d = self.docs[x]
            # to samo zdanie na dwóch stronach BIP (gmina i jej ośrodek) to nie remis
            return ("bip", d.norm) if d.source == "bip" and len(d.norm) >= 40 else base(x)
        lg: dict[tuple, float] = {}
        near = defaultdict(set)
        for i, js in self.candidates(ids).items():
            for j in js:
                key = (i, j) if i < j else (j, i)
                if key not in lg:
                    lg[key] = -99.0 if (blocked and blocked(i, j)) or self.other_job(i, j) else self.logit(*key)
                near[i].add(j)
                near[j].add(i)
        val = lambda x, y: lg[(x, y) if x < y else (y, x)]
        need = math.log(threshold / (1 - threshold))
        need_same = math.log(threshold_same / (1 - threshold_same))
        best, second = {}, {}
        for i, js in near.items():
            per: dict[tuple, dict] = {}
            for j in sorted(js):
                g = per.setdefault((i, self.docs[j].source), {})
                v = val(i, j)
                if grp(j) not in g or v > g[grp(j)][0]:
                    g[grp(j)] = (v, j)
            for k, g in per.items():
                top = sorted(g.values(), reverse=True)
                best[k] = top[0]
                second[k] = top[1][0] if len(top) > 1 else -99.0
        sure, doubt = [], []
        for (i, src), (v, j) in best.items():
            back = best.get((j, self.docs[i].source))
            if v < -0.85 or not back or grp(back[1]) != grp(i) or (i > j and back[1] == i):
                continue
            gap = min(v - second[(i, src)], back[0] - second[(j, self.docs[i].source)])
            p = 1 / (1 + math.exp(-min(30, v)))
            da, db = self.docs[i].deadline, self.docs[j].deadline
            lim = need_same if da and da == db else -0.85 if self.extended(i, j) else need  # -0.85 = 30%
            ok = v >= lim and gap >= margin and self.bip_ok(i, j, p)
            (sure if ok else doubt).append((round(p, 4), i, j))
        return sorted(sure, reverse=True), sorted(doubt, reverse=True)
