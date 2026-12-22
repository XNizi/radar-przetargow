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
from datetime import date, datetime, timedelta, timezone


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
NOT_SECTION = re.compile(r"nieruchomo|plan\w* (zam|postęp)|konkurs\w* ofert|regulamin|sprawozdan|rejestr umów|"
                         r"interpelac|pracy|nabor|nabór|archiw|instrukc|poradnik|rodo|jak złożyć|"
                         r"sprzeda[żz]|dzier[żz]aw|najem|najmu", re.I)
# menu z samymi obrazkami: rozpoznajemy dział po adresie
SECTION_HREF = re.compile(r"/[^?#]*(zamowieni|przetarg|zapytani)[^/?#]*/?($|\?)", re.I)
# linki "BIP", które nie prowadzą do BIP-u jednostki
BAD_BIP_LINK = re.compile(r"gov\.pl/web/bip|google\.|facebook\.|archive\.org|youtube\.|\.pdf($|\?)|"
                          r"/kontakt|mapa-strony|deklaracja|dostepnosc", re.I)
DATE = re.compile(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](20\d{2})\b|\b(20\d{2})-(\d{2})-(\d{2})\b")
# działy podzielone na lata i "aktualne/archiwalne" (np. bip.hel.eu) - ogłoszenia są poziom niżej
_YEAR = date.today().year
SUBCAT = re.compile(rf"^\W*(rok )?({_YEAR}|{_YEAR + 1})( ?r\.?| rok)?\W*$|"
                    rf"^(zam[óo]wienia|przetargi|post[ęe]powania|zapytania)[\w ]{{0,40}} ({_YEAR}|{_YEAR + 1})( ?r\.?| rok)?$|"
                    r"^\W*(og[łl]oszenia |zam[óo]wienia |przetargi |post[ęe]powania |zapytania )?(\w+ )?(aktualn[ey]|bie[żz][ąa]ce|w toku|trwaj[ąa]ce|"
                    r"og[łl]oszone|otwarte)( przetargi| zam[óo]wienia| post[ęe]powania| zapytania| og[łl]oszenia)?\W*$", re.I)
SKIP_EXT = re.compile(r"\.(pdf|docx?|xlsx?|odt|ods|zip|rar|7z|jpg|jpeg|png|xml|xades|sig)$", re.I)

# hosty obsługiwane przez dedykowane zbieracze albo platformy (nie obserwujemy ich tu).
# Uwaga: tylko portale www.gov.pl i samorzad.gov.pl mają własny zbieracz - policja.gov.pl, lasy.gov.pl,
# sądy (sr.gov.pl, so.gov.pl), praca.gov.pl i sw.gov.pl to zwykłe strony i czytamy je tutaj.
OWN_SOURCES = re.compile(r"^((www\.)?gov\.pl|samorzad\.gov\.pl|.*\bezamowienia\.gov\.pl|(.*\.)?epuap\.gov\.pl|"
                         r"(.*\.)?bazakonkurencyjnosci\.funduszeeuropejskie\.gov\.pl|"
                         r"(.*\.)?(platformazakupowa\.pl|ezamawiajacy\.pl|logintrade\.(net|pl)|eb2b\.com\.pl|smartpzp\.pl))$")
SOCIAL = re.compile(r"(^|\.)(facebook|instagram|youtube|linkedin|twitter|x|wikipedia|google|linktr)\.(com|org|pl|ee)$")


def canon(url: str) -> str:
    """Adres do porównań: bez www., bez strony startowej (/index.php, /pl, /start) i końcowego ukośnika."""
    p = urlparse(url if "://" in url else "https://" + url)
    path = re.sub(r"/(index|default|start|home|strona-glowna|bip)?(\.(php|html?|aspx?))?/?$", "", p.path.lower())
    path = re.sub(r"^/(pl|pl-pl)$", "", path.rstrip("/"))
    h = (p.hostname or "").lower()
    return (h[4:] if h.startswith("www.") else h) + path + (f"?{p.query.lower()}" if p.query else "")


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
        if _host(url).removeprefix("www.") != host.removeprefix("www."):
            continue
        text = " ".join(a.get_text(" ").split()) or (a.get("title") or "").strip()
        yield url, text


def external_sections(soup, page_url: str) -> list[str]:
    """Link "Zamówienia publiczne" prowadzący na inny adres (np. mops-kalisz.pl -> mops.kalisz.ibip.pl).
    Pomijamy platformy i portale z własnym zbieraczem oraz strony, które mają własny wpis na liście."""
    host, out = _host(page_url).removeprefix("www."), []
    for a in soup.find_all("a", href=True):
        url = urljoin(page_url, a["href"].strip()).split("#")[0]
        h = _host(url).removeprefix("www.")
        text = " ".join(a.get_text(" ").split()) or (a.get("title") or "").strip()
        if not url.startswith("http") or not h or h == host or h in KNOWN_HOSTS or OWN_SOURCES.search(h) or SOCIAL.search(h):
            continue
        if text and len(text) < 80 and SECTION.search(text) and not re.search(r"zł[óo][żz]", text, re.I) \
                and not NOT_SECTION.search(text) and not SKIP_EXT.search(url) and not _EXT_NO.search(h):
            n = _norm(url)
            if n not in out:
                out.append(n)
    return out[:3]


_EXT_NO = re.compile(r"proebiz\.com|sidaspzp\.pl|finn\.pl|propublico\.pl|postepowania\.pl|uzp\.gov\.pl|"
                     r"europa\.eu|bip\.gov\.pl|zenbox\.pl|^gov\.pl")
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
    """Pobiera stronę; gdy adres nie działa, próbuje: bez www. / z www., a przy złym certyfikacie po http
    i na końcu bez sprawdzania certyfikatu (publiczna strona tylko do odczytu, niczego nie wysyłamy)."""
    host = urlparse(url).hostname or ""
    alt = url.replace("://www.", "://", 1) if host.startswith("www.") else \
        (url.replace("://", "://www.", 1) if host.count(".") == 1 else None)
    first = None
    for u, kw in ((url, {}), (alt, {}), ("http://" + url[8:] if url.startswith("https://") else None, {}),
                  (url, {"verify": False})):
        if not u:
            continue
        if first is not None:
            ssl = "SSL" in first
            if (kw or u.startswith("http://")) and not ssl:
                continue  # te warianty pomagają tylko przy certyfikacie
            if u == alt and re.search(r"HTTP (403|429)", first):
                break  # odmowa - nie próbujemy obejść
        try:
            html, final = get(u, delay=1.0, with_url=True, timeout=30, tries=2, **kw)
            return _note(html), final
        except RuntimeError as e:
            first = first or str(e)
    raise RuntimeError(first)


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


# Gdy na stronie głównej nie ma działu zamówień: podstrony, na których go szukamy (kolejność = szansa).
# Zmierzone 22.12.2026 na 594 stronach bez działu: ok. 4% ma zamówienia głębiej, prawie zawsze w tych miejscach.
_DEEPER = [re.compile(p, re.I) for p in (
    r"mapa (strony|serwisu|biuletynu|witryny)|^sitemap", r"^(link do )?(bip\b|biuletyn informacji)|strona g[łl][óo]wna bip",
    r"^og[łl]oszenia?$|og[łl]oszenia i |informacje,? og[łl]", r"^komunikat", r"menu przedmiot|^urz[ąa]d$|^informacje( publiczne| o sp[óo][łl]ce)?$",
    r"^aktualno[śs]ci$")]


def deeper_sections(soup, page_url: str, limit: int = 5) -> list[str]:
    links, cand = list(_links(soup, page_url)), []
    for rx in _DEEPER:
        hit = next((_norm(u) for u, t in links if t and len(t) < 60 and rx.search(t.strip()) and not SKIP_EXT.search(u)
                    and _norm(u) not in cand and _norm(u) != _norm(page_url)), None)
        if hit:
            cand.append(hit)
    for c in cand[:limit]:
        try:
            sub = BeautifulSoup(_get_page(c)[0], "lxml")
        except RuntimeError:
            continue
        out, single = [], False
        for u, t in _links(sub, c):
            if t and len(t) < 80 and SECTION.search(t) and not NOT_SECTION.search(t) and not SKIP_EXT.search(u):
                if len(t) <= 45 and not re.search(r"\d|informacja o|zapytanie|zaproszenie|o przetargu", t, re.I):
                    if _norm(u) not in out:
                        out.append(_norm(u))
                else:
                    single = True  # pojedyncze ogłoszenie wśród innych - działem jest cała ta podstrona
        if out or single:
            return (out or [c])[:4]
    return []


def _same_unit(bip: str, section: str) -> bool:
    """Na portalu miasta (bip.poznan.pl/bip/vii-lo) menu pokazuje też zamówienia samego urzędu. Dział należy
    do jednostki tylko wtedy, gdy jego adres zaczyna się od jej adresu albo ma ten sam numer jednostki."""
    b, s = urlparse(_norm(bip)), urlparse(_norm(section))
    if b.hostname != s.hostname:
        return True
    root = re.sub(r"(\.html?|\.php|/)$", "", b.path.lower())
    if b.query and set(b.query.lower().split("&")) & set(s.query.lower().split("&")):
        return True
    return root not in ("", "/pl", "/bip", "/index", "/start") and s.path.lower().startswith(root) and not b.query


def find_sections(bip_url: str, _depth: int = 0) -> tuple[list[str], set[str], str]:
    """Zwraca (działy z zamówieniami, linki menu, adres strony, na której je znaleziono)."""
    html, final = _get_page(bip_url)
    soup = BeautifulSoup(html, "lxml")
    nav = {_norm(u) for u, _ in _links(soup, final)}
    first, extra = [], ([], set(), "")
    for u, t in _links(soup, final):
        if t and len(t) < 80 and SECTION.search(t) and not NOT_SECTION.search(t) and not SKIP_EXT.search(u) \
                and not re.search(r"konkurs\w*[-_]ofert", u, re.I):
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
    if _depth == 0:
        first += [x for x in external_sections(soup, final) if x not in first]
        # adres jednostki to często zwykła strona, a zamówienia wiszą na jej BIP-ie (nawet gdy strona ma swój dział)
        bip = find_bip_link(soup, final)
        if bip and not re.search(r"(^|[./])e?bip[.\-]", _host(final)) and not OWN_SOURCES.search(_host(bip)) \
                and not SOCIAL.search(_host(bip)) and canon(bip) not in KNOWN:
            try:
                extra = find_sections(bip, _depth=1)
                if _host(bip).removeprefix("www.") in KNOWN_HOSTS:
                    extra = ([s for s in extra[0] if _same_unit(bip, s)], extra[1], extra[2])
                if not first:
                    return extra
            except RuntimeError:
                pass  # BIP nie działa - zostaje to, co jest na stronie
    if not first and not extra[0]:
        first = deeper_sections(soup, final)
    sections = list(first[:6]) + [x for x in extra[0] if x not in first][:4]
    # jeden poziom niżej: np. "Zamówienia publiczne" -> "Zamówienia do 170 000 zł"
    for s in first[:4]:
        try:
            sub = BeautifulSoup(_get_page(s)[0], "lxml")
        except RuntimeError:
            continue
        for u, t in _links(sub, s):
            n = _norm(u)
            if (t and len(t) < 80 and (SECTION.search(t) or SUBCAT.search(t.strip())) and not NOT_SECTION.search(t)
                    and n not in sections and n not in nav and not SKIP_EXT.search(u)):
                sections.append(n)
    return sections[:12], nav | extra[1], final


# adresy (canon) wszystkich jednostek z listy - BIP-u, który ma własny wpis, nie czytamy drugi raz
KNOWN: set[str] = set()
KNOWN_HOSTS: set[str] = set()


_ITEM_YES = re.compile(r"zapytani|przetarg|zam[óo]wieni|og[łl]oszeni|post[ęe]powani|dostaw|us[łl]ug|robot|wykonani|"
                       r"zakup|budow|remont|modernizac|przebudow|[śs]wiadczeni|wyposa[żz]|konkurs|zaproszeni|"
                       r"ofert|rozeznani|sprzeda[żz]|najem|dzier[żz]aw|termomoderniz|rozbudow|opracowani|dow[óo]z|"
                       r"catering|[żz]ywie|bud[oy]w|napraw|odbi[óo]r|utrzymani|zimow|oprogramowani|nadz[óo]r|"
                       r"organizacj|przew[óo]z|pe[łl]nieni|obs[łl]ug|ubezpieczeni[ea] (maj|mieni|od|kom|poj|flot|gmin|grup)|zagospodarowani|przygotowani|monta[żz]|"
                       r"konserwacj|serwis|ochron\w* (os[óo]b|mieni|fizyczn|obiekt)|sprz[ąa]tani|transport|wyw[óo]z|obj[ęe]cie|zaprojektowani|wymian|"
                       r"instalacj|leasing|kredyt|przegl[ąa]d|wynaj|sukcesywn|prowadzeni|doposa[żz]|pomiar", re.I)
_ITEM_NO = re.compile(r"^(przejd[źz]|poka[żz]|zobacz|wi[ęe]cej|czytaj|strona|nast[ęe]pn|poprzedni|drukuj|"
                      r"(stycze[ńn]|luty|marzec|kwiecie[ńn]|maj|czerwiec|lipiec|sierpie[ńn]|wrzesie[ńn]|"
                      r"pa[źz]dziernik|listopad|grudzie[ńn])\s+\d{4}$)|plan (zam[óo]wie[ńn]|post[ęe]powa[ńn])|"
                      r"mapa (strony|serwisu)|deklaracja dost|skargi|struktura|informator|zwi[ńn] / rozwi[ńn]|"
                      r"^archiwum|zapisz jako|post[ęe]powania zako[ńn]czone|^formularz\w* ofert|^protok[óo][łl]|"
                      r"plik w formacie|^og[łl]oszenia (przetarg|o zam)|^zobacz szczeg|"
                      r"\.(pdf|docx?|xlsx?|txt|odt|zip|exe)\b|brak ofert|uniewa[żz]ni|^\W*((zam[óo]wieni|przetarg|og[łl]oszeni|zapytani|post[ęe]powani)\w*[\w \-–]{0,20})?\brok 20\d\d$|"
                      r"^(lp|nazwa|przedmiot|termin|data)( |$)|^przetargi - |"
                      r"^zam[óo]wienia (publiczne )?(poni[żz]ej|do|powy[żz]ej|o warto)|"
                      r"konkurs\w* ofert\w* na (realizacj|wsparci|powierzeni)|zada[ńn] publicznych|"
                      r"interpelac|zapytani\w* radn|wykaz danych|zestawienie danych|^wydzia[łl]|inspektor\w* ochrony danych|"
                      r"^e-?zam[óo]wienia( publiczne)?$|przetargi w toku|^# |plan og[óo]lny|kwo(cie|ta) zam[óo]wienia|"
                      r"^zapytania ofertowe\b(?!.{0,6}\b(na|nr|dot))|^zam[óo]wienia publiczne w 20|zamiarze przeprowadzenia|"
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


# początek tekstu, który na pewno jest nazwą zamówienia (dla nagłówków i akapitów bez linku - tam trzeba ostrożniej)
_TEXT_ITEM = re.compile(
    r"^(\W|\d|[A-Z]{1,6}[./\d-])*(zapytani[ea] (ofertow|cenow)|zaproszeni[ea] do (sk[łl]adania|z[łl]o[żz]eni)|"
    r"og[łl]oszeni[ea] (o (zam[óo]wieni|przetarg|post[ęe]powani)|przetarg)|przetarg \w+|post[ęe]powani[ea] (o|na|pn|nr|przetarg)|"
    r"zam[óo]wieni[ea] (na|pn|nr|publiczne (na|pn|nr))|dostaw[aęy]|zakup|remont|(prze|roz|nad)?budow[aęy]|wykonani[ea]|"
    r"[śs]wiadczeni[ea]|us[łl]ug[aięy]|sukcesywn|(termo)?modernizacj|opracowani|wymian[aęy]|naprawa|konserwacj|"
    r"organizacja|dow[óo]z|przew[óo]z|odbi[óo]r|pe[łl]nieni|obs[łl]uga|ubezpieczeni|monta[żz]|utrzymani|catering)", re.I)
# dokumenty towarzyszące - nie są osobnym ogłoszeniem
_ATTACH = re.compile(r"za[łl][ąa]cznik|\bza[łl]\.|formularz|wz[óo]r|klauzul|o[śs]wiadczeni|umow[aęy]\b|\bopz\b|\bswz\b|"
                     r"\bsiwz\b|przedmiar|kosztorys|rysun|protok[óo][łl]|wyb[óo]r|wynik|otwarci|uniewa[żz]|rozstrzyg|"
                     r"odpowied[zź]|wyja[śs]nieni|regulamin|sprawozdani|cookie|ciastecz|dodanie (dokument|stron)|"
                     r"deklaracja|najkorzystniejsz|termin (sk|zw|otw)|ofert[ęy] nale[żz]y|zamawiaj[ąa]cy (informuje|oczek)|"
                     r"^(na|do|w) ", re.I)
_MORE = re.compile(r"^\W*(prze)?(czytaj|zobacz|poka[żz]|przejd[źz]|wi[ęe]cej|szczeg[óo][łl]y|rozwi[ńn]|ca[łl]o[śs][ćc])"
                   r"[\w\s→»>.:…]{0,40}$", re.I)
_MENUISH = "[class*=menu], [id*=menu], [class*=sidebar], [class*=pagination], [class*=pager]"
MAX_ITEMS = 80


def _strip_layout(soup) -> None:
    """Usuwa menu, stopki itp. - ale nie wtedy, gdy "menu" w nazwie klasy ma blok z całą treścią strony
    (np. biuletyn.net), ani nagłówków <header> wewnątrz pojedynczego wpisu (WordPress trzyma tam tytuł)."""
    for tag in soup.select("script, style, noscript, nav, footer, aside, .breadcrumb, .breadcrumbs, form select"):
        tag.decompose()
    for tag in soup.select("header"):
        if not tag.decomposed and not tag.find_parent(["article", "main", "li"]):
            tag.decompose()
    total = len(soup.get_text(" ", strip=True)) or 1
    for tag in soup.select(_MENUISH):
        if tag.decomposed or tag.name in ("html", "body"):
            continue
        if tag.find(["main", "article", "h1"]) or len(tag.get_text(" ", strip=True)) > 0.6 * total:
            continue
        tag.decompose()


def _date_near(el) -> str | None:
    ctx = " ".join((el.find_parent(["li", "tr", "article", "div"]) or el).get_text(" ").split())[:400]
    m = DATE.search(ctx)
    if not m:
        return None
    if m.group(3):
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    return f"{m.group(4)}-{m.group(5)}-{m.group(6)}"


def _heading_near(a) -> str:
    """Tytuł wpisu, do którego należy przycisk "czytaj dalej": najbliższy nagłówek w tym samym bloku."""
    el = a
    for _ in range(5):
        el = el.parent
        if el is None or el.name in ("body", "main", "[document]"):
            break
        h = el.find(["h1", "h2", "h3", "h4", "h5"])
        if h:
            if len(el.find_all(["h1", "h2", "h3", "h4", "h5"])) > 2:
                break  # to już lista wielu wpisów - nie wiadomo, który nagłówek jest nasz
            return " ".join(h.get_text(" ").split())
    return ""


def _tkey(t: str) -> str:
    return re.sub(r"\W+", "", t.lower())[:60]


def extract_items(html: str, page_url: str, nav: set[str]) -> list[dict]:
    """Ogłoszenia w dziale: linki, przyciski "czytaj dalej", pliki, a gdy ich nie ma - nagłówki i akapity."""
    soup = BeautifulSoup(html, "lxml")
    _strip_layout(soup)
    sec_path = urlparse(page_url).path.rstrip("/")
    out, seen, titles, files = [], set(), set(), []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")) or not href:
            continue
        url = urljoin(page_url, href).split("#")[0]
        text = " ".join(a.get_text(" ").split()) or (a.get("title") or "").strip()
        if SKIP_EXT.search(urlparse(url).path):
            files.append((a, url, text))
            continue
        if _host(url) != _host(page_url):
            continue
        n = _norm(url)
        if n in nav or n in seen or n == _norm(page_url):
            continue
        under = urlparse(url).path.startswith(sec_path + "/") if sec_path else False
        if re.search(r"^(strona|następna|poprzednia|\d+)$|drukuj|rss|mapa strony|deklaracja dostęp", text, re.I):
            continue
        ctx = ""
        if len(text) < 20 or _MORE.match(text):
            head = _heading_near(a)
            if head:
                text = head
            elif under:
                ctx = " ".join((a.find_parent(["li", "tr", "article", "div"]) or a).get_text(" ").split())[:200]
            else:
                continue
        title = clean_item_title(ctx or text)
        if not title:
            continue
        seen.add(n)
        titles.add(_tkey(title))
        out.append({"url": n, "title": title[:400], "published": _date_near(a), "under": under})
    # jeśli są linki pod adresem działu, to prawie na pewno one są ogłoszeniami
    if any(i["under"] for i in out):
        out = [i for i in out if i["under"]]
    # ogłoszenie jako sam plik (PDF, Word), bez własnej podstrony
    for a, url, text in files:
        text = re.sub(r"\.(pdf|docx?|odt|zip)\b|\(\s*[\d.,]+\s*[kmg]b[^)]*\)", " ", text, flags=re.I)
        title = clean_item_title(text)
        if not title or len(title) < 20 or _ATTACH.search(title) or not _TEXT_ITEM.search(title):
            continue
        k = _tkey(title)
        if k in titles or _norm(url) in seen:
            continue
        titles.add(k)
        seen.add(_norm(url))
        out.append({"url": _norm(url), "title": title[:400], "published": _date_near(a), "under": False})
    # działy, gdzie ogłoszenia to zwykły tekst - tylko gdy linki prawie nic nie dały
    if len(out) < 3:
        for el in soup.find_all(["h2", "h3", "h4", "h5", "p", "li", "td", "strong"]):
            if el.find(["p", "li", "td", "h2", "h3", "h4", "h5", "table"]) or len(out) >= 40:
                continue
            text = " ".join(el.get_text(" ").split())
            if not 25 <= len(text) <= 600 or _ATTACH.search(text[:160]) or not _TEXT_ITEM.search(text):
                continue
            title = clean_item_title(text)
            k = _tkey(title or "")
            if not title or any(k.startswith(x[:40]) or x.startswith(k[:40]) for x in titles if x):
                continue
            titles.add(k)
            # brak własnego adresu: link prowadzi do działu, a skrót tytułu daje stały identyfikator
            out.append({"url": f"{_norm(page_url)}#t{zlib.crc32(k.encode()):08x}", "title": title[:300],
                        "published": _date_near(el), "under": False})
    return out[:MAX_ITEMS]


FINDER = 4  # wersja szukania działów; po podbiciu strony bez działu sprawdzamy od razu od nowa
PARSER = 2  # po zmianie odczytu podbijamy numer: pierwsze przejście nowym odczytem to stan zastany, nie nowości


def _watch_unit(u: dict, entry: dict, store, now, rediscover_days: int) -> tuple[dict, list[dict]]:
    _tl.plats = set()
    recs = []
    age = (now - _ts(entry["found"])).days if entry.get("found") else 999
    if "base" not in entry:
        age = 999  # strona, której nigdy nie udało się przeczytać - próbujemy od nowa
    elif not entry.get("sections"):
        if entry.get("finder") != FINDER:
            age = 999  # poprawione szukanie działu: od razu sprawdzamy ponownie strony, na których go nie było
        rediscover_days = 10 + zlib.crc32(u["bip"].encode()) % 8  # bez działu zaglądamy częściej, rozłożone na dni
    elif "finder" not in entry:
        rediscover_days = zlib.crc32(u["bip"].encode()) % 10  # nowe szukanie działów (także na BIP-ie), rozłożone na dni
    fresh_parser = entry.get("parser") != PARSER
    if age >= rediscover_days:
        sections, nav, base = _own_sections(u, *find_sections(u["bip"]))
        entry = {"found": now.isoformat()[:19], "sections": sections, "base": base, "finder": FINDER,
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
            sections, nav, base = _own_sections(u, *find_sections(u["bip"]))
            entry = {"found": now.isoformat()[:19], "sections": sections, "base": base, "finder": FINDER,
                     "seen_sections": entry.get("seen_sections", [])}
    else:
        nav = set()
    seen_sections = set(entry.get("seen_sections", []))
    items_total, sec_errors, last_err = 0, 0, None
    for s in entry.get("sections", []):
        try:
            html, _ = _get_page(s)
        except RuntimeError as e:
            # jeden zepsuty dział nie może skreślać pozostałych
            sec_errors, last_err = sec_errors + 1, e
            continue
        items = extract_items(html, s, nav)
        items_total += len(items)
        baseline = s not in seen_sections or fresh_parser
        for it in items:
            old = store.get("web:" + it["url"].split("://", 1)[1]) if u.get("wspolny") else None
            if old and old.get("buyer") != u.get("name"):
                continue  # wspólny portal: ta pozycja należy do innej jednostki
            known = store.get("web:" + it["url"].split("://", 1)[1])
            # znacznik "stan zastany" nadajemy raz, przy pierwszym zobaczeniu - późniejsze przebiegi go nie zmieniają
            base_flag = bool((known.get("ext") or {}).get("baseline")) if known else baseline
            recs.append({
                "id": "web:" + it["url"].split("://", 1)[1],
                "source": "bip-www",
                "kind": classify_title(it["title"]),
                "title": it["title"], "buyer": u.get("name"), "buyer_nip": u.get("nip"),
                "city": u.get("gmina"), "province": (u.get("wojewodztwo") or "").lower() or None,
                "published": it["published"], "url": it["url"], "docs_url": it["url"],
                "ext": {"section": s, "baseline": base_flag or None},
            })
        seen_sections.add(s)
    if sec_errors and sec_errors == len(entry["sections"]):
        raise last_err
    entry["parser"] = PARSER
    entry["seen_sections"] = sorted(seen_sections)
    entry["items"] = items_total
    if _tl.plats:
        entry["platforms"] = sorted(_tl.plats)[:20]
    for k in ("error", "fails", "next"):
        entry.pop(k, None)
    return entry, recs


def _own_sections(u: dict, sections: list[str], nav: set[str], base: str):
    """Na wspólnym portalu (bip.malopolska.pl/<jednostka>) menu pokazuje też działy gminy-gospodarza.
    Zostawiamy działy spod adresu jednostki, a gdy takich nie ma - te, których nie ma gospodarz."""
    if u.get("wspolny"):
        path = re.split(r"[,.]", urlparse(u["bip"]).path.rstrip("/"))[0]
        own = [s for s in sections if len(path) > 1 and urlparse(s).path.startswith(path)]
        host = set(u["wspolny"].get("sections") or [])
        sections = own or [s for s in sections if s not in host]
    return sections, nav, base


def _backoff(fails: int) -> int:
    """Za ile dni ponowić stronę, która nie działa: przez 3 dni codziennie, potem coraz rzadziej."""
    return 1 if fails <= 3 else 3 if fails <= 6 else 7 if fails <= 10 else 30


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
    later = 0
    todo, hosts, shared = [], {}, set()
    KNOWN.clear()
    KNOWN.update(canon(b) for b in (clean_url(u.get("bip")) for u in units) if b)
    KNOWN_HOSTS.clear()
    KNOWN_HOSTS.update(re.split(r"[/?]", k)[0] for k in KNOWN)
    for u in units:
        b = clean_url(u.get("bip"))
        if not b:
            continue
        h = _host(b)
        if not h or OWN_SOURCES.search(h) or SOCIAL.search(h) or h.endswith(".bip.gov.pl") or h == "bip.gov.pl":
            continue
        c = canon(b)
        extra = {}
        if h in hosts:
            # wspólny portal: każda jednostka ma swój adres (bip.malopolska.pl/szkola-x), czytamy je osobno
            if c in shared or c == canon(hosts[h]):
                continue
            extra = {"wspolny": entries.get(hosts[h]) or {"sections": []}}
        else:
            hosts[h] = b if "://" in b else "https://" + b
        shared.add(c)
        # podział na części po serwerze (domenie), nie po hoście - żeby subdomeny jednego serwera
        # trafiały do jednego zadania i były odpytywane po kolei, a nie z 19 zadań naraz
        if shard and shard[1] > 1 and zlib.crc32(server_group(h).encode()) % shard[1] != shard[0]:
            continue
        full = b if "://" in b else "https://" + b
        if (entries.get(full) or {}).get("next", "") > now.isoformat()[:10]:
            later += 1  # nie działa od dawna - ponowimy w wyznaczonym dniu
            continue
        todo.append({**u, "bip": full, **extra})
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
            e2["fails"] = e2.get("fails", 0) + 1
            e2["next"] = (now + timedelta(days=_backoff(e2["fails"]))).isoformat()[:10]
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
                     "bez_dzialow": sum(1 for e in entries.values() if "base" in e and not e.get("sections")),
                     "bledy": sum(1 for e in entries.values() if e.get("error")),
                     "nigdy_nie_przeczytane": sum(1 for e in entries.values() if "base" not in e),
                     "odlozone": later}
    store.save_state(state_name(shard), st)
    log(f"  bip-www: sprawdzono {done}, nowych {new}; {st['summary']}")
    store.www_left = getattr(store, "www_left", 0) + left
    return new
