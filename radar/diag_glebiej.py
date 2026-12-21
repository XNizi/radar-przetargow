"""Diagnostyka pod model: wchodzi głębiej w strony bez działu zamówień i zapisuje, co znalazła na podstronach.

Z każdej strony do 14 podstron: 10 najbardziej obiecujących (mapa strony, ogłoszenia, menu BIP...) i 4 losowe,
żeby model widział też zwykłe strony. Pomija strony, których robots.txt nie wpuszcza asystentów AI.
"""
import json
import random
import re
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .diag_linki import ai_ok
from .http import get, server_group
from .sources.generic import (NOT_SECTION, SECTION, SKIP_EXT, _get_page, _links, _norm, extract_items)

HOPE = [(re.compile(p, re.I), w) for p, w in (
    (r"zam[óo]wien|przetarg|zapyta|ofertow", 9), (r"mapa (strony|serwisu|biuletynu|witryny)|sitemap", 8),
    (r"og[łl]oszeni", 7), (r"\bbip\b|biuletyn", 7), (r"menu przedmiot|komunikat|obwieszcz", 6),
    (r"aktualno[śs]|informacj|finans|maj[ąa]t|gospodar", 4), (r"dokument|o (nas|szkole|przedszkolu)|organizac", 2))]


STOP = [0.0]


def score(t: str, u: str) -> int:
    return max([w for rx, w in HOPE if rx.search(t) or rx.search(u.rsplit("/", 1)[-1])] or [0])


def crawl(job):
    g, b = job
    r = {"grupa": g, "bip": b, "strony": []}
    if time.time() > STOP[0]:
        return r
    rnd = random.Random(b)
    try:
        html, final = _get_page(b)
        if not ai_ok(final):
            return {**r, "pominiete": "robots"}
        todo, seen, nav = {}, {_norm(final)}, None
        page, trail, depth = (html, final), [], 0
        for step in range(15):
            if time.time() > STOP[0]:
                break
            soup = BeautifulSoup(page[0], "lxml")
            links = {}
            for u, t in _links(soup, page[1]):
                n = _norm(u)
                if t and not SKIP_EXT.search(u) and n not in links:
                    links[n] = t[:120]
            if nav is None:
                nav = set(links)
            items = extract_items(page[0], page[1], nav if step else set())
            r["strony"].append({
                "url": page[1], "sciezka": trail, "poz": [i["title"][:160] for i in items[:8]], "n": len(items),
                "h": " ".join((soup.title.get_text(" ") if soup.title else "").split())[:120],
                "nowe": [[u, t] for u, t in links.items() if (step == 0 or u not in nav)][:250],
                "dzialy": [[u, t] for u, t in links.items() if len(t) < 80 and SECTION.search(t) and not NOT_SECTION.search(t)][:10]})
            if depth < 3:
                for u, t in links.items():
                    if u not in seen and u not in todo:
                        todo[u] = (t, trail + [t], depth + 1)
            page = None
            while todo and page is None:
                keys = list(todo)
                u = rnd.choice(keys) if step % 4 == 3 else max(keys, key=lambda k: (score(todo[k][0], k), -todo[k][2]))
                t, trail, depth = todo.pop(u)
                seen.add(u)
                try:
                    page = get(u, delay=0.7, tries=1, timeout=25, with_url=True)
                except RuntimeError:
                    continue
            if page is None:
                break
    except Exception as e:  # noqa: BLE001
        r["error"] = str(e)[:200]
    return r


def pick(g: str, urls: list[str], n: int) -> list[tuple[str, str]]:
    """Losowe strony, ale najwyżej 8 z jednego serwera - inaczej jeden dostawca stron szkolnych blokuje kolejkę."""
    out, per = [], Counter()
    for b in random.sample(urls, len(urls)):
        k = server_group(urlparse(b if "://" in b else "https://" + b).hostname or "")
        if per[k] < 8:
            per[k] += 1
            out.append((g, b))
        if len(out) >= n:
            break
    return out


def main(data: str, n: int, out: str):
    E = {}
    for f in Path(data).glob("state/bip_generic*.json"):
        E.update(json.loads(f.read_text(encoding="utf-8")).get("units") or {})
    brak = sorted(b for b, e in E.items() if e.get("base") and not e.get("sections") and not e.get("error"))
    dzial = sorted(b for b, e in E.items() if e.get("sections") and e.get("items"))
    random.seed(33)
    jobs = pick("brak", brak, n) + pick("dzial", dzial, n // 3)
    random.shuffle(jobs)
    STOP[0] = time.time() + 20 * 60
    o = Path(out)
    o.mkdir(exist_ok=True)
    with ThreadPoolExecutor(60) as ex, (o / "dump.jsonl").open("w", encoding="utf-8") as fh:
        for r in ex.map(crawl, jobs):
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("zrzucono:", len(jobs))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
