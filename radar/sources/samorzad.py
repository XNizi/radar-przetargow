"""BIP-y na portalu gov.pl (samorzad.gov.pl i www.gov.pl/web/...).

Na tym portalu stoją tysiące gmin, szkół, przedszkoli, OPS-ów i nadleśnictw.
Każda jednostka ma ten sam szablon, więc jeden parser obsługuje wszystkie.

1. Z rejestru bierzemy jednostki, których BIP jest na gov.pl.
2. Raz ustalamy adres listy zamówień jednostki (zapamiętujemy w stanie).
3. Codziennie czytamy pierwszą stronę listy; nowe pozycje otwieramy i czytamy
   szczegóły (status, rodzaj ogłoszenia, tryb, termin, data publikacji).
"""
import re
from datetime import datetime, timezone


def _ts(v: str) -> datetime:
    """Czas z pliku stanu; stare zapisy nie mają strefy - traktujemy je jako UTC."""
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get

HOSTS = ("samorzad.gov.pl", "www.gov.pl", "gov.pl")
_LIST_HINT = re.compile(r"zam[óo]wieni|zapytani|przetarg", re.I)
_DATE = re.compile(r"(\d{2})\.(\d{2})\.(\d{4})(?:\s+(\d{2}):(\d{2}))?")


def is_govpl(url: str | None) -> bool:
    if not url:
        return False
    p = urlparse(url if "://" in url else "https://" + url)
    if (p.hostname or "").lower() not in HOSTS:
        return False
    # krótkie adresy z rejestrów (www.gov.pl/us-szczecinek) prowadzą do /web/us-szczecinek
    seg = [x for x in p.path.split("/") if x]
    return (len(seg) >= 2 and seg[0] == "web") or (len(seg) == 1 and seg[0] != "web" and "." not in seg[0])


def unit_base(url: str) -> str:
    p = urlparse(url if "://" in url else "https://" + url)
    seg = [x for x in p.path.split("/") if x]
    slug = seg[1] if seg[0] == "web" else seg[0]
    return f"https://{p.hostname}/web/{slug}"


def _pl_date(s: str | None):
    if not s:
        return None
    m = _DATE.search(s)
    if not m:
        return None
    d, mo, y, hh, mm = m.groups()
    return f"{y}-{mo}-{d}T{hh or '00'}:{mm or '00'}:00"


def _links_in_unit(soup, base: str):
    slug_path = urlparse(base).path + "/"
    for a in soup.find_all("a", href=True):
        href = urljoin(base + "/", a["href"])
        p = urlparse(href)
        if p.path.startswith(slug_path) and not p.fragment:
            yield href.split("#")[0], " ".join(a.get_text(" ").split())


def _is_sublist(soup) -> bool:
    """Strona jest listą (a nie pojedynczym ogłoszeniem)."""
    has_items = bool(soup.select("div.art-prev li a[href]"))
    is_notice = bool(soup.select_one("section.public-procurement-area, .public-procurement"))
    has_files = bool(soup.select('a[href*="/attachment/"]'))
    return has_items and not is_notice and not has_files


def discover_lists(base: str, max_depth: int = 2, probe: int = 6) -> list[str]:
    """Szuka w BIP jednostki stron z listami ogłoszeń o zamówieniach.

    Zaczyna od linków ze strony głównej ("Zamówienia publiczne", "Zapytania
    ofertowe"...), schodzi max 2 poziomy. Strona z listą = ma elementy div.art-prev,
    z których przynajmniej jeden jest pojedynczym ogłoszeniem.
    """
    home = BeautifulSoup(get(base, delay=1.0), "lxml")
    queue = []
    for h, t in _links_in_unit(home, base):
        if _LIST_HINT.search(t) and h.rstrip("/") != base and h not in queue:
            queue.append(h)
    queue = [(u, 0) for u in queue[:6]]
    seen, lists = set(), []
    while queue:
        url, depth = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            soup = BeautifulSoup(get(url, delay=1.0), "lxml")
        except RuntimeError:
            continue
        items = parse_list(str(soup), base)
        leaf_found = False
        for href, title in items[:probe]:
            if href in seen:
                continue
            try:
                sub = BeautifulSoup(get(href, delay=1.0), "lxml")
            except RuntimeError:
                continue
            if _is_sublist(sub):
                if depth + 1 <= max_depth:
                    queue.append((href, depth + 1))
            else:
                leaf_found = True
        if leaf_found and url not in lists:
            lists.append(url)
    return lists


def parse_list(html: str, base: str) -> list[tuple[str, str]]:
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for box in soup.select("div.art-prev"):
        for a in box.select("li a[href]"):
            href = urljoin(base + "/", a["href"]).split("?")[0]
            title_el = a.select_one(".title")
            title = " ".join((title_el or a).get_text(" ").split())
            if href in seen or not title:
                continue
            seen.add(href)
            out.append((href, title))
    return out


def parse_detail(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    info: dict = {}
    area = soup.select_one("section.public-procurement-area, .public-procurement")
    if area:
        h3 = area.find("h3")
        if h3:
            info["title"] = " ".join(h3.get_text(" ").split())
        for li in area.select("ul.details li"):
            k = li.find("span")
            if not k:
                continue
            key = k.get_text(" ", strip=True).rstrip(":").lower()
            val = " ".join(li.get_text(" ").replace(k.get_text(" "), "", 1).split())
            info[key] = val
    else:
        h = soup.select_one("main h2, main h1, article h2, article h1")
        if h:
            info["title"] = " ".join(h.get_text(" ").split())
    txt = soup.get_text(" ")
    m = re.search(r"Pierwsza publikacja:\s*([\d.]+\s+[\d:]+)", txt)
    if m:
        info["published"] = _pl_date(m.group(1))
    info["has_files"] = bool(soup.select('a[href*="/attachment/"]'))
    return info


def _record(unit: dict, href: str, title: str, det: dict, baseline: bool = False) -> dict:
    hint = " ".join(filter(None, [det.get("rodzaj ogłoszenia"), det.get("status zamówienia")]))
    kind = classify_title(title or det.get("title"), hint)
    status = (det.get("status zamówienia") or "").lower()
    if kind == "nowe" and status in ("zakończone", "anulowane"):
        kind = "wynik"
    return {
        "id": "gov:" + urlparse(href).path,
        "source": "bip-govpl",
        "kind": kind,
        # tytuł z listy: na karcie pierwszym nagłówkiem bywa "Materiały" (nazwa bloku z plikami)
        "title": title or det.get("title"),
        "buyer": unit.get("name"),
        "buyer_nip": unit.get("nip"),
        "city": unit.get("gmina") or unit.get("city"),
        "province": unit.get("wojewodztwo"),
        "published": det.get("published"),
        "deadline": _pl_date(det.get("data zakończenia")),
        "url": href,
        "docs_url": href,
        "ext": {**{k: v for k, v in det.items() if k in ("status zamówienia", "rodzaj ogłoszenia",
                                                         "tryb zamówienia", "numer zamówienia",
                                                         "opis zamówienia", "has_files")},
                **({"baseline": True} if baseline else {})},
    }


def collect(store, units: list[dict], log=print, rediscover_days: int = 30,
            max_units: int | None = None, budget_min: float = 120, per_list: int = 10):
    """Przechodzi jednostki po kolei, w ramach budżetu czasu.

    Gdy budżet się skończy, zapamiętuje miejsce i następny przebieg zaczyna od niego.
    per_list - ile najnowszych pozycji z listy sprawdzamy (nowe są na górze).
    """
    import time
    t0 = time.time()
    st = store.state("bip_govpl")
    lists = st.setdefault("lists", {})
    now = datetime.now(timezone.utc)
    new = errors = done = 0
    todo = sorted((u for u in units if is_govpl(u.get("bip"))), key=lambda u: u["id"])
    if max_units:
        todo = todo[:max_units]
    skip = set(st.get("skip", []))
    cursor = st.get("cursor", 0) % max(1, len(todo))
    order = todo[cursor:] + todo[:cursor]
    log(f"  bip-govpl: {len(todo)} jednostek, start od #{cursor}")
    for u in order:
        if time.time() - t0 > budget_min * 60:
            log("  bip-govpl: koniec budżetu czasu, dokończę w następnym przebiegu")
            break
        done += 1
        base = unit_base(u["bip"])
        entry = lists.get(base) or {}
        try:
            age = (now - _ts(entry["found"])).days if entry.get("found") else 999
            if age >= rediscover_days:
                entry = {"urls": discover_lists(base), "found": now.isoformat()[:19],
                         "visited": entry.get("visited") or []}
                lists[base] = entry
            visited = entry.setdefault("visited", [])
            for list_url in entry.get("urls") or []:
                # pierwsza wizyta na liście = stan zastany, nie nowości (data publikacji i tak rozstrzyga, gdy jest)
                first = list_url not in visited
                html = get(list_url, params={"page": 1, "size": 25}, delay=1.0)
                for href, title in parse_list(html, base)[:per_list]:
                    nid = "gov:" + urlparse(href).path
                    if store.has(nid) or nid in skip:
                        continue
                    page = get(href, delay=1.0)
                    soup = BeautifulSoup(page, "lxml")
                    if _is_sublist(soup):
                        skip.add(nid)  # podkategoria, nie ogłoszenie
                        if href not in entry["urls"]:
                            entry["urls"].append(href)
                        continue
                    if store.upsert(_record(u, href, title, parse_detail(page), baseline=first)):
                        new += 1
                if first:
                    visited.append(list_url)
        except RuntimeError as e:
            errors += 1
            entry["error"] = str(e)[:200]
            lists[base] = entry
    st["skip"] = sorted(skip)[-20000:]
    st["cursor"] = (cursor + done) % max(1, len(todo))
    st["last_run"] = now.isoformat()[:19]
    store.save_state("bip_govpl", st)
    log(f"  bip-govpl: nowych {new}, błędów {errors}")
    return new
