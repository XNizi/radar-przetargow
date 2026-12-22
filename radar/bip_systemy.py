"""Tor BIP, krok 1: na jakim systemie stoi BIP każdego zamawiającego.

Kolejność: jednostki, które już ogłaszały w BZP (rejestr zamawiających), od tych z największą liczbą przetargów.
Dla każdej otwieramy stronę i jej BIP, i zapisujemy ślady systemu: generator, podpis wykonawcy w stopce,
charakterystyczne ścieżki plików i kształt adresów. Na tej podstawie wybieramy, pod co pisać osobne parsery.
"""
import collections
import json
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .http import server_group
from .sources import generic as g
from .store import Store
from .units import all_units

_BY = re.compile(r"(?:realizacja|wykonanie|projekt i wykonanie|created by|powered by|system bip|dostawca|obsługa techniczna|"
                 r"producent|silnik|cms|oprogramowanie)\s*:?\s*[-–]?\s*([\w.\-& ]{3,40})", re.I)
_BYLINK = re.compile(r"realizacja|wykonanie|projekt|cms|system bip|created|powered|copyright", re.I)


def signature(html: str, url: str) -> dict:
    s = BeautifulSoup(html, "lxml")
    host = urlparse(url).hostname or ""
    gen = s.find("meta", attrs={"name": re.compile("^generator$", re.I)})
    text = " ".join(s.get_text(" ").split())
    ext = collections.Counter()
    for a in s.find_all("a", href=True)[-25:]:  # stopka
        h = (urlparse(urljoin(url, a["href"])).hostname or "").removeprefix("www.")
        if h and server_group(h) != server_group(host) and not g.SOCIAL.search(h) and not h.endswith("gov.pl"):
            ext[h] += 1
    assets = collections.Counter()
    for t in s.find_all(["script", "link"], src=True) + s.find_all("link", href=True):
        p = urlparse(urljoin(url, t.get("src") or t.get("href"))).path
        assets["/".join(p.split("/")[:3])[:50]] += 1
    shapes = collections.Counter()
    for u, _ in g._links(s, url):
        p = urlparse(u)
        shapes[re.sub(r"[a-ząćęłńóśźż][a-ząćęłńóśźż_-]{4,}", "x", re.sub(r"\d+", "9", p.path.lower()))[:40]
               + ("?" + "&".join(re.findall(r"(\w+)=", p.query))[:40] if p.query else "")] += 1
    return {"host": host, "gen": (gen.get("content") or "")[:60] if gen else None,
            "podpis": [x.strip()[:40] for x in _BY.findall(text[-1500:])][:3],
            "stopka": [h for h, _ in ext.most_common(4)], "pliki": [a for a, _ in assets.most_common(5)],
            "adresy": [a for a, _ in shapes.most_common(4)]}


def one(j: dict, stop: float) -> dict:
    if time.time() > stop:
        return {**j, "error": "czas"}
    try:
        html, final = g._get_page(j["url"])
        out = {**j, "www": signature(html, final)}
        b = g.find_bip_link(BeautifulSoup(html, "lxml"), final)
        if b and not g.OWN_SOURCES.search(g._host(b)) and not g.SOCIAL.search(g._host(b)):
            try:
                h2, f2 = g._get_page(b)
                out["bip"] = {"url": f2, **signature(h2, f2)}
            except RuntimeError:
                pass
        return out
    except Exception as e:  # noqa: BLE001
        return {**j, "error": str(e)[:120]}


def main(data: str, n: int, out: str, minutes: float = 40):
    st = Store(data)
    cnt = collections.Counter(re.sub(r"\D", "", str(r.get("buyer_nip") or "")) for _, r in st._index.values()
                              if r["source"] == "bzp")
    keys = {json.loads(x)["key"] for x in (st.root / "registry" / "buyers.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()}
    jobs = {}
    for u in all_units(st):
        b, nip = g.clean_url(u.get("bip")), re.sub(r"\D", "", str(u.get("nip") or ""))
        if not b or nip not in keys or g.OWN_SOURCES.search(g._host(b)) or g.SOCIAL.search(g._host(b)) or g._host(b).endswith("bip.gov.pl"):
            continue
        jobs.setdefault(g.canon(b), {"url": b, "nip": nip, "name": u.get("name"), "bzp": cnt[nip]})
    todo = sorted(jobs.values(), key=lambda x: -x["bzp"])[:n]
    random.seed(1)
    random.shuffle(todo)
    print("zamawiających ze stroną:", len(jobs), "sprawdzam:", len(todo))
    stop = time.time() + minutes * 60
    with ThreadPoolExecutor(64) as ex:
        R = list(ex.map(lambda j: one(j, stop), todo))
    o = Path(out)
    o.mkdir(exist_ok=True)
    with (o / "dump.jsonl").open("w", encoding="utf-8") as fh:
        for r in R:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("odczytane:", sum("www" in r for r in R), "z osobnym BIP:", sum("bip" in r for r in R),
          "błędy:", collections.Counter("czas" if r.get("error") == "czas" else "strona" for r in R if "error" in r))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
