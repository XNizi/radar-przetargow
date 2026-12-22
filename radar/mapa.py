"""Mapa BIP-ów: jedna lista wszystkich jednostek z adresem BIP, systemem, działem zamówień i stanem odczytu.

Osobny tor - pisze tylko do folderu bip/ w repo danych, nie rusza zbierania przetargów.
Kolejność: A - ogłaszali w BZP (od największych), B - mają już znany dział zamówień, C - reszta.
  bip/mapa.jsonl  - jeden wiersz na stronę
  bip/MAPA.md     - podsumowanie do czytania
Stan: potwierdzone (świeże ogłoszenia z datą), stare (tylko starsze niż 90 dni), niepewne (pozycje bez dat),
platforma (odsyła na platformę zakupową), nieodczytane (dział ma treść, a my nic nie widzimy),
dzial_pusty (dział istnieje, ale nic w nim nie ma), bez_dzialu, blad.
"""
import argparse
import collections
import json
import re
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from bs4 import BeautifulSoup

from .bip_systemy import signature
from .coverage import _norm
from .http import server_group
from .sources import generic as g
from .store import Store
from .units import all_units

VER = 2  # po zmianie szukania/odczytu podbijamy - stare wiersze mapy zostaną sprawdzone od nowa
# rozpoznanie systemu ze śladów; liczone przy podsumowaniu, więc nowe reguły nie wymagają ponownego obchodu
RULES = [("wikom", r"wikom"), ("naszbip", r"naszbip"), ("biuletyn.net", r"biuletyn\.net"), ("madkom", r"madkom"),
         ("edupage", r"edupage|asc applied"), ("szkolnastrona", r"szkolnastrona"), ("4bip", r"4bip"), ("ibip", r"ibip\.pl"),
         ("e-bip", r"e-bip\.org"), ("bip.net.pl", r"bip\.net\.pl"), ("nowybip", r"nowybip"), ("naszops", r"naszops|naszdps"),
         ("mojregion", r"mojregion|rbip"), ("biposwiata/bipszkola", r"biposwiata|bipszkol|szkolnybip|bipdlaszkol"),
         ("bip.malopolska", r"bip\.malopolska"), ("wrotapodlasia", r"podlaskie\.eu|wrotapodlasia"), ("lubelskie", r"lubelskie\.pl"),
         ("finn", r"finn\.pl"), ("nbip", r"nbip\.pl"), ("bip.info.pl", r"bip\.info\.pl"), ("abip/zeto", r"abip|zeto"),
         ("logonet", r"logonet"), ("extranet", r"extranet"), ("alfatv", r"alfatv"), ("sputnik", r"sputnik"), ("wordpress", r"wp-content|wordpress"),
         ("joomla", r"joomla"), ("drupal", r"drupal"), ("typo3", r"typo3")]


def system_of(row: dict) -> str:
    sig = row.get("slady") or {}
    t = " ".join([row.get("bip") or "", sig.get("gen") or "", *sig.get("podpis", []), *sig.get("stopka", []), *sig.get("pliki", [])]).lower()
    return next((n for n, rx in RULES if re.search(rx, t)), "nieznany")


def plan(st: Store) -> list[dict]:
    keys, hosts, names = {}, {}, {}
    cnt = collections.Counter(re.sub(r"\D", "", str(r.get("buyer_nip") or "")) for _, r in st._index.values() if r["source"] == "bzp")
    for line in (st.root / "registry" / "buyers.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        b = json.loads(line)
        n = max(1, cnt[b["key"]])
        keys[b["key"]] = n
        w = g.clean_url(b.get("www"))
        if w and not g.SOCIAL.search(g._host(w)) and not g.OWN_SOURCES.search(g._host(w)):
            hosts[g.canon(w)] = n
        nm = _norm(b.get("name") or "")
        if len(nm.split()) >= 2:
            names[nm] = 0 if nm in names else n  # dwie różne jednostki o tej samej nazwie - nie zgadujemy
    known = {}
    for f in (st.root / "state").glob("bip_generic*z18.json"):
        for k, e in (json.loads(f.read_text(encoding="utf-8")).get("units") or {}).items():
            known[k] = bool(e.get("sections"))
    out = {}
    for u in all_units(st):
        b = g.clean_url(u.get("bip"))
        h = g._host(b) if b else ""
        if not h or g.OWN_SOURCES.search(h) or g.SOCIAL.search(h) or h.endswith("bip.gov.pl"):
            continue
        n = keys.get(re.sub(r"\D", "", str(u.get("nip") or ""))) or hosts.get(g.canon(b)) or names.get(_norm(u.get("name") or "")) or 0
        c = g.canon(b)
        if c in out and out[c]["bzp"] >= n:
            continue
        out[c] = {"id": c, "nazwa": u.get("name"), "nip": u.get("nip"), "woj": u.get("wojewodztwo"), "gmina": u.get("gmina"),
                  "www": b, "bzp": n, "grupa": "A" if n else "B" if known.get(b) else "C"}
    return sorted(out.values(), key=lambda x: (x["grupa"], -x["bzp"], zlib.crc32(x["id"].encode())))


def visit(u: dict) -> dict:
    r = {**u, "v": VER, "data": date.today().isoformat(), "stan": "blad"}
    g._tl.plats = set()
    try:
        secs, nav, base = g.find_sections(u["www"])
        r["bip"] = base or u["www"]
        html, final = g._get_page(r["bip"])
        r["slady"] = signature(html, final)
        r["dzialy"] = secs
        n = with_date = 0
        fresh, bodies, titles = "", 0, []
        for s in secs[:6]:
            try:
                page = g._get_page(s)[0]
                items = g.extract_items(page, s, nav)
            except RuntimeError:
                continue
            n += len(items)
            with_date += sum(bool(i["published"]) for i in items)
            fresh = max([fresh] + [i["published"] for i in items if i["published"] and i["published"] <= r["data"]])
            titles += [i["title"][:90] for i in items[:3]]
            soup = BeautifulSoup(page, "lxml")
            g._strip_layout(soup)
            bodies += len(soup.get_text(" ", strip=True))
        plats = sorted(p for p in g._tl.plats)[:5]
        good = [t for t in titles if not g._ATTACH.search(t)]
        limit = (date.today() - timedelta(days=90)).isoformat()
        # "potwierdzone" tylko przy świeżym wpisie z datą; reszta to sygnał, co trzeba sprawdzić
        stan = "potwierdzone" if fresh >= limit and good else "platforma" if plats and (n < 3 or not fresh) else \
            "stare" if fresh else "niepewne" if n else "bez_dzialu" if not secs else "dzial_pusty" if bodies < 900 else "nieodczytane"
        r.update(ogloszen=n, z_data=with_date, najnowsze=fresh or None, przyklady=titles[:3], platformy=plats, stan=stan)
    except Exception as e:  # noqa: BLE001 - jedna strona nie zatrzymuje reszty
        r["blad"] = str(e)[:140]
    return r


def load(root: Path) -> dict[str, dict]:
    p = root / "bip" / "mapa.jsonl"
    return {(r := json.loads(x))["id"]: r for x in p.read_text(encoding="utf-8").splitlines() if x.strip()} if p.exists() else {}


def crawl(data: str, part: int, parts: int, minutes: float, workers: int, out: str, groups: str):
    st = Store(data)
    todo = plan(st)
    g.KNOWN.update(x["id"] for x in todo)
    g.KNOWN_HOSTS.update(re.split(r"[/?]", k)[0] for k in g.KNOWN)
    done = {k for k, r in load(st.root).items() if r.get("v") == VER}
    mine = [u for u in todo if u["grupa"] in groups and u["id"] not in done
            and zlib.crc32(server_group(g._host(u["www"])).encode()) % parts == part]
    print("plan:", dict(collections.Counter(u["grupa"] for u in todo)), "ta część:", len(mine))
    stop = time.time() + minutes * 60
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with ThreadPoolExecutor(workers) as ex, open(out, "w", encoding="utf-8") as fh:
        for r in ex.map(lambda u: visit(u) if time.time() < stop else None, mine):
            if r:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                n += 1
    print("zmapowano", n, "z", len(mine))


def merge(data: str, files: list[str]):
    st = Store(data)
    m = load(st.root)
    for f in files:
        for x in Path(f).read_text(encoding="utf-8").splitlines():
            if x.strip():
                r = json.loads(x)
                m[r["id"]] = r
    d = st.root / "bip"
    d.mkdir(exist_ok=True)
    rows = sorted(m.values(), key=lambda r: (r["grupa"], -r["bzp"], r["id"]))
    for r in rows:
        r["system"] = system_of(r)
    (d / "mapa.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    total = collections.Counter(u["grupa"] for u in plan(st))
    C = collections.Counter
    ST = ["potwierdzone", "platforma", "stare", "niepewne", "nieodczytane", "dzial_pusty", "bez_dzialu", "blad"]
    HD = " | ".join(["potwierdzone", "na platformie", "tylko stare", "niepewne", "nieodczytane", "dział pusty", "bez działu", "błąd strony"])
    rows2 = [r for r in rows if r.get("v") == VER]
    L = [f"# Mapa BIP-ów ({date.today().isoformat()})", "", f"| Grupa | Stron | Zmapowane | {HD} |", "|" + "---|" * 11]
    names = {"A": "A – ogłaszali w BZP", "B": "B – mają dział zamówień", "C": "C – reszta"}
    for k in "ABC":
        s = C(r["stan"] for r in rows2 if r["grupa"] == k)
        L.append(f"| {names[k]} | {total[k]} | {sum(s.values())} | " + " | ".join(str(s[x]) for x in ST) + " |")
    L += ["", "## Systemy (grupa A)", "", f"| System | Stron | {HD} |", "|" + "---|" * 10]
    ok = [r for r in rows2 if r["grupa"] == "A" and r["stan"] != "blad"]
    for sysn, cnt in C(r["system"] for r in ok).most_common(40):
        s = C(r["stan"] for r in ok if r["system"] == sysn)
        L.append(f"| {sysn} | {cnt} | " + " | ".join(str(s[x]) for x in ST) + " |")
    (d / "MAPA.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print("\n".join(L))
    unk = [r for r in ok if r["system"] == "nieznany"]
    print("nieznane - podpisy:", C(p for r in unk for p in (r["slady"].get("podpis") or [])).most_common(25))
    print("nieznane - stopki:", C(p for r in unk for p in (r["slady"].get("stopka") or [])).most_common(40))
    print("nieznane - pliki:", C(p for r in unk for p in (r["slady"].get("pliki") or [])).most_common(40))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("co", choices=["crawl", "merge"])
    ap.add_argument("data")
    ap.add_argument("files", nargs="*")
    ap.add_argument("--part", type=int, default=0)
    ap.add_argument("--parts", type=int, default=1)
    ap.add_argument("--minutes", type=float, default=60)
    ap.add_argument("--workers", type=int, default=40)
    ap.add_argument("--groups", default="ABC")
    ap.add_argument("--out", default="wynik/mapa.jsonl")
    a = ap.parse_args()
    crawl(a.data, a.part, a.parts, a.minutes, a.workers, a.out, a.groups) if a.co == "crawl" else merge(a.data, a.files)
