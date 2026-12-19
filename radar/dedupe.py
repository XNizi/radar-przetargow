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

PRIORITY = ["bzp", "ezamowienia", "platformazakupowa", "ezamawiajacy", "logintrade", "eb2b", "josephine",
            "sidas", "finn", "ted", "bk", "bip-govpl", "bip-ssdip", "bip-www"]
_BZP_NO = re.compile(r"(20\d\d)\s*/\s*BZP\s*0*(\d{5,9})", re.I)
_OCDS = re.compile(r"ocds-148610-[0-9a-f-]{36}")


class _DSU:
    def __init__(self):
        self.p = {}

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


_NOT_PURCHASE = re.compile(r"sprzeda[żz]|dzier[żz]aw|najem|najmu|przetarg\w* ustn|nieruchomo|zbyci|licytac", re.I)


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


def _site(r: dict) -> str:
    from urllib.parse import urlparse
    return (urlparse(r.get("url") or "").hostname or "").lower()


def _current(members, deadline, today: date) -> bool:
    """Czy przetarg jest "na teraz": termin ofert w przyszłości, a bez terminu - świeża publikacja."""
    t = today.isoformat()
    if deadline:
        return deadline[:10] >= t
    recent = (today - timedelta(days=30)).isoformat()
    pub = min((m["published"] for m in members if m.get("published")), default=None)
    if pub:
        return pub[:10] >= recent
    week = (today - timedelta(days=7)).isoformat()
    return any(not (m.get("ext") or {}).get("baseline") and (m.get("first_seen") or "")[:10] >= week for m in members)


def build(store, log=print, today: date | None = None, fuzzy_days: int = 60) -> dict:
    today = today or date.today()
    recs = [rec for _, rec in store._index.values() if relevant(rec, today)]
    by_id = {r["id"]: r for r in recs}
    dsu = _DSU()
    for r in recs:
        dsu.find(r["id"])

    # 1-2. twarde klucze
    keyed: dict[str, list[str]] = defaultdict(list)
    for r in recs:
        for k in (_bzp_no(r), _ocds(r)):
            if k:
                keyed[k].append(r["id"])
    hard = 0
    for ids in keyed.values():
        for other in ids[1:]:
            if dsu.find(ids[0]) != dsu.find(other):
                dsu.union(ids[0], other)
                hard += 1

    # 3. adres postępowania z BZP -> rekord platformy
    linked = 0
    for r in recs:
        if r["source"] != "bzp":
            continue
        eid = expected_id((r.get("ext") or {}).get("platform_url") or "", r)
        if eid and eid in by_id and dsu.find(eid) != dsu.find(r["id"]):
            dsu.union(r["id"], eid)
            linked += 1

    # 4. przybliżenie: kandydaci z tym samym dniem terminu albo tym samym początkiem tytułu
    since = (today - timedelta(days=fuzzy_days)).isoformat()
    pool = [r for r in recs if (r.get("published") or r.get("first_seen") or "")[:10] >= since
            or (r.get("deadline") or "")[:10] >= today.isoformat()]
    blocks: dict[str, list[dict]] = defaultdict(list)
    for r in pool:
        nt = _norm(r.get("title") or "")
        if len(nt) < 15:
            continue
        # numer sprawy na początku tytułu (np. "ZP.271.5.2026 ...") psuje porównanie - zdejmujemy go
        nt2 = re.sub(r"^[a-z]{1,6} ?\d[\d ]{3,}\d{4} ", "", nt)
        if r.get("deadline"):
            blocks["d:" + r["deadline"][:10]].append(r)
        blocks["t:" + " ".join(nt2.split()[:4])].append(r)
    fuzzy = 0
    for group in blocks.values():
        if len(group) < 2 or len(group) > 400:
            continue
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a["source"] == b["source"] and a["source"] not in ("bip-www",):
                    continue  # w obrębie jednego źródła (poza BIP-ami) dubli nie ma - mają własne id
                if a["source"] == b["source"] == "bip-www" and _site(a) != _site(b):
                    continue  # dwa różne BIP-y z takim samym tytułem to dwie różne sprawy
                if dsu.find(a["id"]) == dsu.find(b["id"]):
                    continue
                if a.get("deadline") and b.get("deadline") and a["deadline"][:10] != b["deadline"][:10]:
                    continue
                if not same_title(a.get("title") or "", b.get("title") or ""):
                    continue
                if a.get("buyer_nip") and b.get("buyer_nip") and a["buyer_nip"] != b["buyer_nip"]:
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
        deadline = next((m["deadline"] for m in members if m.get("deadline")), None)
        out.append({
            "id": main["id"], "title": main.get("title"),
            "buyer": next((m["buyer"] for m in members if m.get("buyer")), None),
            "buyer_nip": next((m["buyer_nip"] for m in members if m.get("buyer_nip")), None),
            "province": next((m["province"] for m in members if m.get("province")), None),
            "cpv": next((m["cpv"] for m in members if m.get("cpv")), None),
            "published": min((m["published"] for m in members if m.get("published")), default=None),
            "deadline": deadline,
            "first_seen": min((m.get("first_seen") or "9") for m in members),
            "baseline": all((m.get("ext") or {}).get("baseline") for m in members),
            "bzp": next((k for k in map(_bzp_no, members) if k), None),
            "aktualny": _current(members, deadline, today),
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
             "laczen": {"numer_bzp_lub_ocds": hard, "adres_platformy": linked, "przyblizenie": fuzzy}}
    store.save_state("dedupe", stats)
    log(f"dedupe: {len(recs)} ogłoszeń -> {len(out)} przetargów ({multi} z kilku źródeł), "
        f"aktualnych {stats['aktualnych']}; {stats['laczen']}")
    return stats
