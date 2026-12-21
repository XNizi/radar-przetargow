"""Diagnostyka pod model szukający działu zamówień: linki ze stron głównych jednostek (bez treści stron).

Grupy: "brak" = skaner nie znalazł działu, "dzial" = znalazł. Pomijamy strony, których robots.txt nie wpuszcza
asystentów AI, bo zrzut ogląda także Claude.
"""
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser

from bs4 import BeautifulSoup

from .http import get
from .sources.generic import _get_page, find_sections


def ai_ok(url: str) -> bool:
    p = urlparse(url)
    try:
        txt = get(f"{p.scheme}://{p.netloc}/robots.txt", delay=0.5, tries=1, timeout=15)
    except RuntimeError:
        return True
    rp = RobotFileParser()
    rp.parse(txt.splitlines())
    return all(rp.can_fetch(a, url) for a in ("ClaudeBot", "Claude-User", "Claude-SearchBot"))


def one(job):
    g, b = job
    r = {"grupa": g, "bip": b}
    try:
        html, final = _get_page(b)
        if not ai_ok(final):
            return {**r, "pominiete": "robots"}
        s = BeautifulSoup(html, "lxml")
        r.update(url=final, len=len(html), title=(s.title.get_text(" ", strip=True) if s.title else "")[:120],
                 skrypty=len(s.find_all("script")), ramki=[f.get("src") for f in s.find_all(["frame", "iframe"])][:5])
        r["linki"] = [[urljoin(final, a["href"].strip())[:220],
                       (" ".join(a.get_text(" ").split()) or a.get("title") or a.get("aria-label")
                        or " ".join(i.get("alt", "") for i in a.find_all("img")) or "")[:120]]
                      for a in s.find_all("a", href=True)][:400]
        r["tekst"] = " ".join(s.get_text(" ").split())[:300]
        r["dzialy_teraz"] = find_sections(b)[0]
    except Exception as e:  # noqa: BLE001
        r["error"] = str(e)[:200]
    return r


def main(data: str, n: int, out: str):
    E = {}
    for f in Path(data).glob("state/bip_generic*.json"):
        E.update(json.loads(f.read_text(encoding="utf-8")).get("units") or {})
    brak = sorted(b for b, e in E.items() if e.get("base") and not e.get("sections") and not e.get("error"))
    dzial = sorted(b for b, e in E.items() if e.get("sections") and e.get("items"))
    random.seed(21)
    jobs = [("brak", b) for b in random.sample(brak, min(n, len(brak)))] + [("dzial", b) for b in random.sample(dzial, n // 2)]
    o = Path(out)
    o.mkdir(exist_ok=True)
    with ThreadPoolExecutor(40) as ex, (o / "dump.jsonl").open("w", encoding="utf-8") as fh:
        for r in ex.map(one, jobs):
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print("brak działu w stanie:", len(brak), "zrzucono:", len(jobs))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]), sys.argv[3])
