"""Uniwersalny obserwator BIP-ów i stron zamawiających (własne domeny, różne CMS-y).

1. Odkrywanie (raz na 30 dni na jednostkę): na stronie BIP szukamy linków do
   działów typu "Zamówienia publiczne", "Zapytania ofertowe", "Zamówienia do
   170 000 zł", "Przetargi" (bez nieruchomości) - także jeden poziom niżej.
2. Codziennie: otwieramy każdy dział i wyciągamy linki do pojedynczych ogłoszeń
   (ten sam host, dłuższy tekst linku, nie z menu). Link, którego jeszcze nie
   było, to nowe ogłoszenie.
3. Przy pierwszym obejrzeniu działu wszystkie linki zapisujemy jako "stan
   wyjściowy" (nie trafiają do zestawienia), żeby nie zasypać go archiwum.

Nie zadziała wszędzie (strony w JS, nietypowe menu) - wtedy jednostka trafia do
raportu state/bip_generic.json z opisem problemu.
"""
import json
import re
import warnings
import zlib

from bs4 import XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone


def _ts(v: str) -> datetime:
    """Czas z pliku stanu; stare zapisy nie mają strefy - traktujemy je jako UTC."""
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get, server_group

SECTION = re.compile(
    r"zam[óo]wieni[ae] publiczn|zam[óo]wieni[ae] (do|poniżej|powyżej|o warto)|zapytani[ae] ofertow|"
    r"^przetargi$|przetargi i zam|og[łl]oszeni[ae] o zam[óo]wieni|zam[óo]wieni[ae] bagateln|"
    r"zam[óo]wieni[ae]( |$)|rozeznani[ae] rynku|postępowani[ae] o udzieleni|zaproszeni[ae] do składania|"
    r"przetarg|zapytani[ae] cenow|post[ęe]powani[ae] (przetargow|poniżej|do \d)|"
    r"zam[óo]wieni(a|ach)\b|informacj[ae] o zam[óo]wieni",
    re.I,
)
NOT_SECTION = re.compile(r"nieruchomo|plan (zam|postęp)|regulamin|sprawozdan|rejestr umów|"
                         r"interpelac|pracy|nabor|nabór|archiw|instrukc|poradnik|rodo|jak złożyć|"
                         r"sprzeda[żz]|dzier[żz]aw|najem|najmu", re.I)
# menu z samymi obrazkami: rozpoznajemy dział po adresie
SECTION_HREF = re.compile(r"/[^?#]*(zamowieni|przetarg|zapytani)[^/?#]*/?($|\?)", re.I)
# linki "BIP", które nie prowadzą do BIP-u jednostki
BAD_BIP_LINK = re.compile(r"gov\.pl/web/bip|google\.|facebook\.|archive\.org|youtube\.|\.pdf($|\?)|"
                          r"/kontakt|mapa-strony|deklaracja|dostepnosc", re.I)
DATE = re.compile(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](20\d{2})\b|\b(20\d{2})-(\d{2})-(\d{2})\b")
SKIP_EXT = re.compile(r"\.(pdf|docx?|xlsx?|odt|ods|zip|rar|7z|jpg|jpeg|png|xml|xades|sig)$", re.I)

# hosty obsługiwane przez dedykowane zbieracze albo platformy (nie obserwujemy ich tu)
OWN_SOURCES = re.compile(r"(^|\.)(gov\.pl|platformazakupowa\.pl|ezamawiajacy\.pl|logintrade\.(net|pl)|"
                         r"eb2b\.com\.pl|smartpzp\.pl|ezamowienia\.gov\.pl|epuap\.gov\.pl)$")


def _host(url):
    return (urlparse(url).hostname or "").lower()


def _norm(url: str) -> str:
    p = urlparse(url)
    return f"{p.scheme}://{p.netloc.lower()}{p.path.rstrip('/') or '/'}" + (f"?{p.query}" if p.query else "")


def _links(soup, base_url: str):
    host = _host(base_url)
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        url = urljoin(base_url, href).split("#")[0]
        if _host(url) != host:
            continue
        text = " ".join(a.get_text(" ").split()) or (a.get("title") or "").strip()
        yield url, text


_BIP_LINK = re.compile(r"\bBIP\b|biuletyn informacji publicznej", re.I)


def find_bip_link(soup, page_url: str) -> str | None:
    """Na zwykłej stronie (np. szkoły) szuka linku do jej BIP-u - zwykle na innym hoście."""
    for a in soup.find_all("a", href=True):
        text = " ".join(a.get_text(" ").split()) + " " + (a.get("title") or "") + " " + \
            " ".join(img.get("alt", "") for img in a.find_all("img"))
        href = urljoin(page_url, a["href"].strip())
        if BAD_BIP_LINK.search(href):
            continue
        if href.startswith("http") and (_BIP_LINK.search(text) or re.search(r"(^|[./])bip[.\-]|/bip(/|$)", href, re.I)):
            if _norm(href) != _norm(page_url):
                return href
    return None


# linki z BIP-ów do platform zakupowych - z nich uczymy się, którzy zamawiający są na jakich platformach
PLATFORM_RX = re.compile(r"https?://(?:[\w-]+\.)+(?:ezamawiajacy\.pl|logintrade\.net|eb2b\.com\.pl|e-zp\.finn\.pl)"
                         r"(?:/[^\s\"'<>]*)?|https?://platformazakupowa\.pl/pn/[\w-]+", re.I)
_tl = threading.local()


def _note(html: str) -> str:
    plats = getattr(_tl, "plats", None)
    if plats is not None and html:
        for m in PLATFORM_RX.finditer(html):
            plats.add(m.group(0).split("#")[0][:200])
    return html


def _get_page(url: str):
    """Pobiera stronę; gdy adres z www. nie działa (częste na edupage, szkolnastrona), próbuje bez www."""
    try:
        html, final = get(url, delay=1.0, with_url=True, timeout=30)
        _note(html)
        return html, final
    except RuntimeError as e:
        p = urlparse(url)
        if "SSL" in str(e) and url.startswith("https://"):
            # zły / wygasły certyfikat na stronie jednostki: publiczna strona do odczytu, próbujemy zwykłego http
            return get("http://" + url[len("https://"):], delay=1.0, with_url=True, timeout=30)
        if not (p.hostname or "").startswith("www."):
            raise
        return get(url.replace("://www.", "://", 1), delay=1.0, with_url=True, timeout=30)


def clean_url(u: str) -> str | None:
    """Naprawia popsute adresy z rejestrów, np. 'http:// https://x.pl/bip' albo 'https://p12.eduportal. bielsko.pl'."""
    u = (u or "").strip()
    if not u:
        return None
    m = re.findall(r"https?://\S+", u)
    if len(m) > 1:
        u = m[-1]
    u = re.sub(r"\s+", "", u)
    u = re.sub(r"^(https?://)+", lambda mm: re.findall(r"https?://", mm.group(0))[-1], u)
    if "://" not in u:
        u = "https://" + u
    return u if urlparse(u).hostname else None


def find_sections(bip_url: str, _depth: int = 0) -> tuple[list[str], set[str], str]:
    """Zwraca (działy z zamówieniami, linki menu, adres strony, na której je znaleziono)."""
    html, final = _get_page(bip_url)
    soup = BeautifulSoup(html, "lxml")
    nav = {_norm(u) for u, _ in _links(soup, final)}
    first = []
    for u, t in _links(soup, final):
        if t and len(t) < 80 and SECTION.search(t) and not NOT_SECTION.search(t) and not SKIP_EXT.search(u):
            n = _norm(u)
            if n not in first and n != _norm(final):
                first.append(n)
    if not first:
        for u, t in _links(soup, final):
            if SECTION_HREF.search(urlparse(u).path + "?") and not NOT_SECTION.search(t or "") \
                    and not NOT_SECTION.search(urlparse(u).path) and not SKIP_EXT.search(u):
                n = _norm(u)
                if n not in first and n != _norm(final):
                    first.append(n)
    if not first and _depth == 0:
        # strona bez działu zamówień - może to zwykła strona szkoły z linkiem do BIP-u
        bip = find_bip_link(soup, final)
        if bip:
            return find_sections(bip, _depth=1)
    sections = list(first[:6])
    # jeden poziom niżej: np. "Zamówienia publiczne" -> "Zamówienia do 170 000 zł"
    for s in first[:4]:
        try:
            sub = BeautifulSoup(_note(get(s, delay=1.0, timeout=30)), "lxml")
        except RuntimeError:
            continue
        for u, t in _links(sub, s):
            n = _norm(u)
            if (t and len(t) < 80 and SECTION.search(t) and not NOT_SECTION.search(t)
                    and n not in sections and n not in nav and not SKIP_EXT.search(u)):
                sections.append(n)
    return sections[:10], nav, final


_ITEM_YES = re.compile(r"zapytani|przetarg|zam[óo]wieni|og[łl]oszeni|post[ęe]powani|dostaw|us[łl]ug|robot|wykonani|"
                       r"zakup|budow|remont|modernizac|przebudow|[śs]wiadczeni|wyposa[żz]|konkurs|zaproszeni|"
                       r"ofert|rozeznani|sprzeda[żz]|najem|dzier[żz]aw|termomoderniz|rozbudow|opracowani|dow[óo]z|"
                       r"catering|[żz]ywie|bud[oy]w|naprawa|odbi[óo]r|utrzymani|zimowe", re.I)
_ITEM_NO = re.compile(r"^(przejd[źz]|poka[żz]|zobacz|wi[ęe]cej|czytaj|strona|nast[ęe]pn|poprzedni|drukuj|"
                      r"(stycze[ńn]|luty|marzec|kwiecie[ńn]|maj|czerwiec|lipiec|sierpie[ńn]|wrzesie[ńn]|"
                      r"pa[źz]dziernik|listopad|grudzie[ńn])\s+\d{4}$)|plan (zam[óo]wie[ńn]|post[ęe]powa[ńn])|"
                      r"mapa (strony|serwisu)|deklaracja dost|skargi|struktura|informator|zwi[ńn] / rozwi[ńn]|"
                      r"^archiwum|zapisz jako|post[ęe]powania zako[ńn]czone|^formularz\w* ofert|^protok[óo][łl]|"
                      r"plik w formacie|^og[łl]oszenia (przetarg|o zam)|^zobacz szczeg|"
                      r"\.(pdf|docx?|xlsx?|txt|odt|zip|exe)\b|brak ofert|uniewa[żz]ni|rok 20\d\d$|"
                      r"^(lp|nazwa|przedmiot|termin|data)( |$)|^przetargi - |"
                      r"^zam[óo]wienia (publiczne )?(poni[żz]ej|do|powy[żz]ej|o warto)|"
                      r"konkurs\w* ofert\w* na (realizacj|wsparci|powierzeni)|zada[ńn] publicznych|"
                      r"podcast|^\d+$|\.(pdf|docx?|xlsx?|odt|zip|rar|xml|jpe?g|png)\s*$", re.I)
_ITEM_PREFIX = re.compile(r"^(czytaj dalej( na temat)?:?|więcej o:?)\s*", re.I)


def clean_item_title(text: str) -> str | None:
    """Tytuł ogłoszenia albo None, gdy link wygląda na element menu / plik / stronicowanie."""
    t = _ITEM_PREFIX.sub("", " ".join((text or "").split())).strip(" -–»>")
    t = re.sub(r"\s*(przejd[źz] dalej|czytaj (dalej|wi[ęe]cej)|wi[ęe]cej)\s*[»>.]*$", "", t, flags=re.I).strip()
    # sama nazwa działu ("Zamówienia publiczne", "Przetargi") to nie ogłoszenie
    if re.fullmatch(r"(zam[óo]wienia( publiczne)?|przetargi|zapytania ofertowe|og[łl]oszenia|post[ęe]powania)"
                    r"( (i|oraz) [\w ]{3,30})?( \d{4})?", t, re.I):
        return None
    if len(t) < 12 or _ITEM_NO.search(t) or not _ITEM_YES.search(t):
        return None
    return t


def extract_items(html: str, page_url: str, nav: set[str]) -> list[dict]:
    """Linki do pojedynczych ogłoszeń w dziale."""
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.select("nav, header, footer, aside, script, style, noscript, .breadcrumb, .breadcrumbs, "
                           "[class*=menu], [id*=menu], [class*=sidebar], [class*=pagination], [class*=pager]"):
        tag.decompose()
    sec_path = urlparse(page_url).path.rstrip("/")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        url = urljoin(page_url, a["href"].strip()).split("#")[0]
        if _host(url) != _host(page_url) or SKIP_EXT.search(urlparse(url).path):
            continue
        n = _norm(url)
        if n in nav or n in seen or n == _norm(page_url):
            continue
        text = " ".join(a.get_text(" ").split()) or (a.get("title") or "").strip()
        under = urlparse(url).path.startswith(sec_path + "/") if sec_path else False
        # krótkie linki ("więcej", "czytaj") bierzemy tylko spod adresu działu
        if len(text) < 20 and not under:
            continue
        if re.fullmatch(r"(czytaj|więcej|zobacz|szczegóły|pokaż)[\w\s→»>.]*", text, re.I) and not under:
            continue
        if re.search(r"^(strona|następna|poprzednia|\d+)$|drukuj|rss|mapa strony|deklaracja dostęp", text, re.I):
            continue
        seen.add(n)
        # data w okolicy linku
        ctx = " ".join((a.find_parent(["li", "tr", "article", "div"]) or a).get_text(" ").split())[:400]
        m = DATE.search(ctx)
        pub = None
        if m:
            if m.group(3):
                pub = f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
            else:
                pub = f"{m.group(4)}-{m.group(5)}-{m.group(6)}"
        title = clean_item_title(text if len(text) >= 20 else ctx[:200])
        if not title:
            continue
        out.append({"url": n, "title": title, "published": pub, "under": under})
    # jeśli są linki pod adresem działu, to prawie na pewno one są ogłoszeniami
    if any(i["under"] for i in out):
        out = [i for i in out if i["under"]]
    return out[:60]


def _watch_unit(u: dict, entry: dict, store, now, rediscover_days: int) -> tuple[dict, list[dict]]:
    _tl.plats = set()
    recs = []
    age = (now - _ts(entry["found"])).days if entry.get("found") else 999
    if age >= rediscover_days:
        sections, nav, base = find_sections(u["bip"])
        entry = {"found": now.isoformat()[:19], "sections": sections, "base": base,
                 "seen_sections": entry.get("seen_sections", [])}
    elif entry.get("sections"):
        # menu strony liczymy na bieżąco (nie trzymamy go w stanie - byłoby za duże)
        try:
            html, final = _get_page(entry.get("base") or u["bip"])
            nav = {_norm(x) for x, _ in _links(BeautifulSoup(html, "lxml"), final)}
        except RuntimeError as e:
            if "HTTP 404" not in str(e) and "HTTP 410" not in str(e):
                raise
            # strona się przeniosła - szukamy działów od nowa od adresu z rejestru
            sections, nav, base = find_sections(u["bip"])
            entry = {"found": now.isoformat()[:19], "sections": sections, "base": base,
                     "seen_sections": entry.get("seen_sections", [])}
    else:
        nav = set()
    seen_sections = set(entry.get("seen_sections", []))
    items_total = 0
    for s in entry.get("sections", []):
        items = extract_items(_note(get(s, delay=1.0, timeout=30)), s, nav)
        items_total += len(items)
        baseline = s not in seen_sections
        for it in items:
            recs.append({
                "id": "web:" + it["url"].split("://", 1)[1],
                "source": "bip-www",
                "kind": classify_title(it["title"]),
                "title": it["title"], "buyer": u.get("name"), "buyer_nip": u.get("nip"),
                "city": u.get("gmina"), "province": (u.get("wojewodztwo") or "").lower() or None,
                "published": it["published"], "url": it["url"], "docs_url": it["url"],
                "ext": {"section": s, "baseline": baseline or None},
            })
        seen_sections.add(s)
    entry["seen_sections"] = sorted(seen_sections)
    entry["items"] = items_total
    if _tl.plats:
        entry["platforms"] = sorted(_tl.plats)[:20]
    entry.pop("error", None)
    return entry, recs


def state_name(shard=None) -> str:
    return f"bip_generic_{shard[0]}z{shard[1]}" if shard and shard[1] > 1 else "bip_generic"


def collect(store, units: list[dict], log=print, budget_min: float = 120,
            rediscover_days: int = 30, workers: int = 8, shard: tuple[int, int] | None = None):
    """shard=(i, n): ten przebieg bierze tylko co n-ty host (równoległe zadania w Actions)."""
    t0 = time.time()
    st = store.state(state_name(shard))
    if not st and shard and shard[1] > 1:
        # nowy podział na części: przejmujemy wszystko, co już wiemy o stronach z tej części
        # (z poprzedniego pojedynczego stanu i z części przy innej liczbie zadań)
        units_known = {}
        for f in sorted((store.root / "state").glob("bip_generic*.json")):
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            for k, v in (data.get("units") or {}).items():
                if zlib.crc32(server_group(_host(k) or "").encode()) % shard[1] == shard[0]:
                    prev = units_known.get(k)
                    if not prev or (v.get("found") or "") >= (prev.get("found") or ""):
                        units_known[k] = v
        st = {"units": units_known}
    entries = st.setdefault("units", {})
    now = datetime.now(timezone.utc)
    todo, hosts = [], set()
    for u in units:
        b = clean_url(u.get("bip"))
        if not b:
            continue
        h = _host(b)
        if not h or OWN_SOURCES.search(h) or h.endswith(".bip.gov.pl") or h in hosts:
            continue
        hosts.add(h)  # jedna jednostka na host - działy znajdziemy z jej strony
        # podział na części po serwerze (domenie), nie po hoście - żeby subdomeny jednego serwera
        # trafiały do jednego zadania i były odpytywane po kolei, a nie z 19 zadań naraz
        if shard and shard[1] > 1 and zlib.crc32(server_group(h).encode()) % shard[1] != shard[0]:
            continue
        todo.append({**u, "bip": b if "://" in b else "https://" + b})
    todo.sort(key=lambda u: u["bip"])
    # przeplatamy serwery (round-robin), żeby wątki nie czekały w kolejce do jednego serwera
    groups: dict[str, list] = {}
    for u in todo:
        groups.setdefault(server_group(_host(u["bip"]) or ""), []).append(u)
    lanes = sorted(groups.values(), key=len, reverse=True)
    todo = [lane[i] for i in range(max((len(x) for x in lanes), default=0)) for lane in lanes if i < len(lane)]
    cursor = st.get("cursor", 0) % max(1, len(todo))
    order = todo[cursor:] + todo[:cursor]
    part = f" (część {shard[0] + 1} z {shard[1]})" if shard and shard[1] > 1 else ""
    log(f"  bip-www{part}: {len(todo)} stron, start od #{cursor}, {workers} wątków")
    lock = threading.Lock()
    new = done = 0
    stop = threading.Event()

    def work(u):
        if stop.is_set() or time.time() - t0 > budget_min * 60:
            stop.set()
            return u, None, None, "budżet"
        key = u["bip"]
        try:
            entry, recs = _watch_unit(u, dict(entries.get(key) or {}), store, now, rediscover_days)
            return u, entry, recs, None
        except Exception as e:  # noqa: BLE001 - jedna strona nie może zatrzymać reszty
            e2 = dict(entries.get(key) or {})
            e2["error"] = str(e)[-220:]
            e2.setdefault("found", now.isoformat()[:19])
            return u, e2, [], str(e)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(work, u) for u in order]
        for f in as_completed(futures):
            u, entry, recs, err = f.result()
            if err == "budżet":
                continue
            with lock:
                done += 1
                entry["checked"] = now.isoformat()[:19]
                entries[u["bip"]] = entry
                for r in recs:
                    if store.upsert(r) and not (r.get("ext") or {}).get("baseline"):
                        new += 1
    st["cursor"] = (cursor + done) % max(1, len(todo))
    st["last_run"] = now.isoformat()[:19]
    ok = sum(1 for e in entries.values() if e.get("sections") and not e.get("error"))
    # ile stron z tej części nie zostało sprawdzonych w ciągu ostatnich ~20 godzin (do dokończenia)
    fresh = (now - timedelta(hours=20)).isoformat()[:19]
    left = sum(1 for u in todo if (entries.get(u["bip"]) or {}).get("checked", "") < fresh)
    st["summary"] = {"stron": len(todo), "z_dzialami": ok, "do_sprawdzenia": left,
                     "bez_dzialow": sum(1 for e in entries.values() if not e.get("sections") and not e.get("error")),
                     "bledy": sum(1 for e in entries.values() if e.get("error"))}
    store.save_state(state_name(shard), st)
    log(f"  bip-www: sprawdzono {done}, nowych {new}; {st['summary']}")
    store.www_left = getattr(store, "www_left", 0) + left
    return new
