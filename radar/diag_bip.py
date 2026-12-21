"""Diagnostyka: dlaczego przetargu znanego z BZP nie mamy ze strony zamawiającego?

Losuje przetargi z BZP, których skaner stron nie znalazł, i ręcznie przechodzi stronę zamawiającego
(maks. 14 stron na jednostkę, z normalną przerwą między zapytaniami). Wynik dla każdego przetargu:
  parser   - tytuł jest na stronie działu, który już czytamy (gubi go nasz parser)
  dzial    - tytuł jest, ale na innej podstronie (czytamy nie ten dział albo żaden)
  platforma- strona tylko odsyła do platformy zakupowej (na BIP-ie tego przetargu nie ma)
  brak     - nie znaleziono ani tytułu, ani odesłania
  blad     - strona nie odpowiada
"""
import collections
import json
import random
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .coverage import _norm, same_title
from .http import get
from .sources.samorzad import is_govpl
from .sources.ssdip import is_ssdip
from .store import Store
from .units import all_units

_GO = re.compile(r"zam[oó]wieni|przetarg|zapytani|post[eę]powani|\bbip\b|biuletyn", re.I)
_PLAT = re.compile(r"platformazakupowa\.pl|ezamawiajacy\.pl|logintrade|eb2b|e-propublico|ezamowienia\.gov\.pl|"
                   r"josephine|e-zp\.finn|sidaspzp|smartpzp|ezamowienia\.", re.I)


def _key(title: str) -> str:
    """Środek tytułu: 45 znaków po normalizacji, bez sygnatury na początku."""
    w = _norm(title).split()
    while w and (any(c.isdigit() for c in w[0]) or len(w[0]) <= 3):
        w.pop(0)
    return " ".join(w)[:45].strip()


def check(job: dict) -> dict:
    key, sections = _key(job["title"]), job["sections"]
    plat, pages, err, seen = None, 0, None, set()

    def look(url):
        nonlocal plat, pages
        html = get(url, delay=1.0, tries=2, timeout=25)
        pages += 1
        m = _PLAT.search(html)
        if m and not plat:
            plat = m.group(0).lower()
        soup = BeautifulSoup(html, "lxml")
        return key in _norm(soup.get_text(" ")), soup

    for u in sections[:4]:
        seen.add(u)
        try:
            if look(u)[0]:
                return {**job, "wynik": "parser", "gdzie": u, "stron": pages}
        except Exception as e:  # noqa: BLE001
            err = str(e)[:120]
    queue = [(job["bip"], 0)]
    host_root = ".".join((urlparse(job["bip"]).hostname or "").split(".")[-2:])
    while queue and pages < 14:
        u, depth = queue.pop(0)
        if u in seen:
            continue
        seen.add(u)
        try:
            found, soup = look(u)
        except Exception as e:  # noqa: BLE001
            err = str(e)[:120]
            continue
        if found:
            return {**job, "wynik": "dzial", "gdzie": u, "stron": pages}
        if depth >= 3:
            continue
        nxt = []
        for a in soup.find_all("a", href=True):
            t = " ".join((a.get_text(" ") + " " + (a.get("title") or "")).split())
            h = urljoin(u, a["href"]).split("#")[0]
            ph = urlparse(h).hostname or ""
            if h.startswith("http") and (_GO.search(t) or _GO.search(h)) and h not in seen \
                    and (ph.endswith(host_root) or "bip" in ph) \
                    and not re.search(r"\.(pdf|docx?|zip|odt|xlsx?)$", h, re.I):
                nxt.append((0 if re.search(r"zam[oó]wieni|przetarg|zapytani", t, re.I) else 1, h))
        for _, h in sorted(set(nxt))[:8]:
            queue.append((h, depth + 1))
        queue.sort(key=lambda x: 0 if re.search(r"zamowieni|przetarg|zapytani", x[0], re.I) else 1)
    w = "platforma" if plat else ("blad" if not pages else "brak")
    return {**job, "wynik": w, "platforma_na_stronie": plat, "blad": err, "stron": pages}


def main(data: str, n: int = 100, out: str = "diag.json"):
    s = Store(data)
    recs = [r for _, r in s._index.values()]
    E = {}
    for f in Path(data).glob("state/bip_generic_*z18.json"):
        E.update(json.loads(f.read_text(encoding="utf-8"))["units"])
    by_host, by_nip = collections.defaultdict(list), collections.defaultdict(list)
    for r in recs:
        if r["source"].startswith("bip-"):
            by_host[(urlparse(r["url"]).hostname or "").lower()].append(r.get("title") or "")
    for u in all_units(s):
        nip = re.sub(r"\D", "", str(u.get("nip") or ""))
        if len(nip) == 10 and u.get("bip") in E and not is_govpl(u["bip"]) and not is_ssdip(u["bip"]):
            by_nip[nip].append(u["bip"])
    groups = {"z_dzialem": [], "bez_dzialu": []}
    for r in recs:
        ext = r.get("ext") or {}
        if r["source"] != "bzp" or ext.get("noticeType") != "ContractNotice" or \
                not "2026-12-10" <= (r.get("published") or "")[:10] <= "2026-12-19":
            continue
        for b in by_nip.get(re.sub(r"\D", "", str(r.get("buyer_nip") or "")), [])[:1]:
            h = (urlparse(b).hostname or "").lower()
            if len(_key(r["title"])) < 25 or any(same_title(r["title"], t) for t in by_host.get(h, []) if t):
                continue
            sec = E[b].get("sections") or []
            sec = [x if isinstance(x, str) else x.get("url") for x in sec]
            groups["z_dzialem" if sec else "bez_dzialu"].append(
                {"title": r["title"][:160], "buyer": r["buyer"], "bip": b, "sections": sec,
                 "bzp_platforma": ext.get("platform_url")})
    random.seed(7)
    jobs = []
    for g, rows in groups.items():
        one = list({x["bip"]: x for x in rows}.values())
        print(g, "kandydatów", len(rows), "stron", len(one))
        jobs += [{**x, "grupa": g} for x in random.sample(one, min(n, len(one)))]
    with ThreadPoolExecutor(24) as ex:
        res = list(ex.map(check, jobs))
    for g in groups:
        print("==", g, dict(collections.Counter(x["wynik"] for x in res if x["grupa"] == g)))
    for x in res:
        print(json.dumps({k: x.get(k) for k in ("grupa", "wynik", "title", "bip", "sections", "gdzie",
                                                "platforma_na_stronie", "blad", "stron")}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 100)
