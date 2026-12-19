"""BIP-y na rządowej platformie SSDIP (*.bip.gov.pl), ok. 2 tys. jednostek.

Każda jednostka ma:
  /zamowienia-publiczne/   tabela zamówień (nazwa, termin, tryb, data aktualizacji),
                           posortowana od najnowszych zmian
  /articles/index.rss      RSS 20 najnowszych artykułów - tu małe jednostki często
                           wrzucają zapytania ofertowe jako zwykłe artykuły
"""
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get

_VIEW = re.compile(r"/publiccontracts/view/(\d+)")
# tytuły artykułów, które wyglądają na zamówienia
_PROC = re.compile(
    r"zapytani[ea] ofertow|zapytanie o cen|zam[óo]wieni[ea] publiczn|og[łl]oszenie o zam[óo]wieniu|"
    r"przetarg|rozeznani[ea] (cenow|rynku)|szacowani[ea] warto|zaproszenie do (złożenia|składania) ofert|"
    r"\bdostaw[aęy]\b|\bzakup\b|wyb[óo]r (wykonawcy|dostawcy)|nab[óo]r ofert",
    re.I,
)
_NOT_PROC = re.compile(r"nieruchomo|stanowisk|nab[óo]r na|zatrudni|dzierżaw|najm|lokal[ui]? (mieszk|użytk)", re.I)


def is_ssdip(url: str | None) -> bool:
    if not url:
        return False
    h = (urlparse(url if "://" in url else "https://" + url).hostname or "").lower()
    return h.endswith(".bip.gov.pl")


def base_of(url: str) -> str:
    h = urlparse(url if "://" in url else "https://" + url).hostname.lower()
    return f"https://{h}"


def parse_table(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out, seen = [], set()
    for tr in soup.select("#content tr"):
        tds = tr.find_all("td")
        a = tr.find("a", href=_VIEW)
        if not a or len(tds) < 5:
            continue
        pid = _VIEW.search(a["href"]).group(1)
        if pid in seen:
            continue
        seen.add(pid)
        cells = [" ".join(td.get_text(" ").split()) for td in tds]
        out.append({"pid": pid, "title": " ".join(a.get_text(" ").split()),
                    "deadline": cells[2] if cells[2] not in ("brak", "-", "") else None,
                    "mode": cells[3], "modified": cells[4]})
    return out


def parse_detail(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    info = {}
    for dt in soup.select("dl.view dt"):
        dd = dt.find_next_sibling("dd")
        if dd:
            info[dt.get_text(" ", strip=True).lower()] = " ".join(dd.get_text(" ").replace("\xa0", " ").split())
    body = soup.select_one(".tresc_oferty")
    if body:
        info["opis"] = " ".join(body.get_text(" ").split())[:600]
    return info


def parse_rss(xml: str) -> list[dict]:
    soup = BeautifulSoup(xml, "xml")
    out = []
    for it in soup.find_all("item"):
        title = " ".join((it.title.get_text() if it.title else "").split())
        link = (it.link.get_text() if it.link else "").strip()
        pub = None
        if it.pubDate:
            try:
                pub = parsedate_to_datetime(it.pubDate.get_text()).isoformat()[:19]
            except (TypeError, ValueError):
                pass
        desc = " ".join((it.description.get_text() if it.description else "").split())
        out.append({"title": title, "link": link, "published": pub, "desc": desc})
    return out


def is_procurement_article(title: str, desc: str = "") -> bool:
    text = f"{title} {desc}"
    return bool(_PROC.search(text)) and not _NOT_PROC.search(title)


def _iso_deadline(s: str | None):
    if not s:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?", s)
    if not m:
        return None
    return f"{m.group(1)}T{m.group(2) or '00:00'}:00"


def collect(store, units: list[dict], log=print, budget_min: float = 60, per_list: int = 10):
    t0 = time.time()
    st = store.state("bip_ssdip")
    bases = {}
    for u in units:
        if is_ssdip(u.get("bip")):
            bases.setdefault(base_of(u["bip"]), u)
    todo = sorted(bases.items())
    cursor = st.get("cursor", 0) % max(1, len(todo))
    order = todo[cursor:] + todo[:cursor]
    errors = st.setdefault("errors", {})
    new = done = 0
    blocked = 0
    # bip.gov.pl odrzuca (403) zapytania z serwerów GitHuba: nie walimy w zamknięte drzwi codziennie,
    # tylko raz na 7 dni sprawdzamy, czy blokada zniknęła
    since = st.get("blocked_since")
    if since and (datetime.now(timezone.utc) - datetime.fromisoformat(since).replace(tzinfo=timezone.utc)).days < 7:
        log(f"  bip-ssdip: serwer bip.gov.pl blokuje nas (403) od {since[:10]}, pomijam do ponownej próby")
        return 0
    log(f"  bip-ssdip: {len(todo)} jednostek, start od #{cursor}")
    for base, u in order:
        if time.time() - t0 > budget_min * 60:
            log("  bip-ssdip: koniec budżetu czasu, dokończę w następnym przebiegu")
            break
        done += 1
        host = urlparse(base).hostname
        if host == "ssdip.bip.gov.pl":
            continue
        try:
            # 1) tabela zamówień
            html, final = get(base + "/zamowienia-publiczne/", delay=0.4, with_url=True)
            if (urlparse(final).hostname or "").lower() != host:
                # jednostka nie istnieje - SSDIP przekierowuje na swoją stronę główną
                errors[base] = f"przekierowanie na {urlparse(final).hostname}"
                continue
            rows = parse_table(html)
            for r in rows[:per_list]:
                nid = f"ssdip:{host}:{r['pid']}"
                if store.has(nid):
                    continue
                url = f"{base}/publiccontracts/view/{r['pid']}"
                det = parse_detail(get(url, delay=0.4))
                title = det.get("tytuł zamówienia") or r["title"]
                rodzaj = det.get("rodzaj ogłoszenia", "")
                if store.upsert({
                    "id": nid, "source": "bip-ssdip",
                    "kind": classify_title(title, rodzaj),
                    "title": title, "buyer": det.get("ogłaszający") or u.get("name"),
                    "buyer_nip": u.get("nip"), "city": det.get("miasto") or u.get("gmina"),
                    "province": (det.get("województwo") or u.get("wojewodztwo") or "").lower() or None,
                    "published": r["modified"], "deadline": _iso_deadline(r["deadline"]),
                    "url": url, "docs_url": url,
                    "ext": {"tryb": r["mode"], "rodzaj": rodzaj or None, "opis": det.get("opis")},
                }):
                    new += 1
            # 2) artykuły z RSS, które wyglądają na zamówienia
            for a in parse_rss(get(base + "/articles/index.rss", delay=0.4)):
                if not a["link"] or not is_procurement_article(a["title"], a["desc"]):
                    continue
                m = re.search(r"/articles/view/(\d+)", a["link"])
                nid = f"ssdip-art:{host}:{m.group(1) if m else a['link']}"
                if store.upsert({
                    "id": nid, "source": "bip-ssdip",
                    "kind": classify_title(a["title"]),
                    "title": a["title"], "buyer": u.get("name"), "buyer_nip": u.get("nip"),
                    "city": u.get("gmina"), "province": (u.get("wojewodztwo") or "").lower() or None,
                    "published": a["published"], "url": a["link"].replace("http://", "https://", 1),
                    "docs_url": a["link"], "ext": {"opis": a["desc"][:400] or None, "artykul": True},
                }):
                    new += 1
            errors.pop(base, None)
        except RuntimeError as e:
            errors[base] = str(e)[:160]
            if "HTTP 403" in str(e):
                blocked += 1
                if blocked >= 5:
                    st["blocked_since"] = datetime.now(timezone.utc).isoformat()[:19]
                    log("  bip-ssdip: 5 razy z rzędu 403 - serwer blokuje, przerywam")
                    break
                continue
        blocked = 0
        st.pop("blocked_since", None)
    st["cursor"] = (cursor + done) % max(1, len(todo))
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("bip_ssdip", st)
    log(f"  bip-ssdip: sprawdzono {done}, nowych {new}, jednostek z błędem {len(errors)}")
    return new
