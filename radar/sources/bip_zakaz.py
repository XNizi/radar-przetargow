"""Skaner BIP-ów, które mają w robots.txt Disallow: / dla wszystkich.

Lista w radar/bip_zakaz.txt. Nie sprawdza robots.txt — świadomie.
Prosta heurystyka: szuka linków z słowami kluczowymi zamówień.
"""
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..http import get
from ..store import Store

_KEYWORDS = re.compile(
    r"zamówien|przetarg|zapytan|ogłoszen|postępowan|do\s*170|poniżej\s*progu|rozeznan",
    re.I,
)
_SKIP = re.compile(r"\.(pdf|docx?|xlsx?|zip|rar|jpg|png|gif)$|rss|print|drukuj", re.I)


def _load_urls() -> list[str]:
    p = Path(__file__).parent.parent / "bip_zakaz.txt"
    if not p.exists():
        return []
    return [ln.strip() for ln in p.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.startswith("#")]


def _extract(html: str, base: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    seen = set()
    for a in soup.find_all("a", href=True):
        text = (a.get_text() or "").strip()
        href = a["href"].strip()
        if not text or len(text) < 15 or _SKIP.search(href):
            continue
        if not _KEYWORDS.search(text) and not _KEYWORDS.search(href):
            continue
        url = urljoin(base, href)
        if urlparse(url).netloc != urlparse(base).netloc:
            continue
        if url in seen:
            continue
        seen.add(url)
        out.append({"title": text[:300], "url": url})
        if len(out) >= 40:
            break
    return out


def collect(store: Store, log=print, max_sites: int = 0) -> int:
    urls = _load_urls()
    if max_sites:
        urls = urls[:max_sites]
    n = 0
    for i, url in enumerate(urls, 1):
        try:
            html = get(url, delay=1.8, timeout=30)
            items = _extract(html, url)
            for it in items:
                rec = {
                    "id": f"bipz:{urlparse(it['url']).path}",
                    "source": "bip-zakaz",
                    "title": it["title"],
                    "url": it["url"],
                    "buyer": urlparse(url).netloc,
                    "kind": "zapytanie",
                }
                if store.upsert(rec):
                    n += 1
            log(f"  [{i}/{len(urls)}] {urlparse(url).netloc}: {len(items)} linków")
        except Exception as e:
            log(f"  [{i}/{len(urls)}] {url} — błąd: {e}")
    return n
