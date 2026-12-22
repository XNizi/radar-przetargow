"""Wspólny klient HTTP: grzeczne tempo, ponowienia, jeden User-Agent."""
import random
import re
import threading
import time

import requests
import urllib3

# serwery GitHuba nie mają IPv6: bez tego strony z adresem IPv6 dają mylące "Network is unreachable"
urllib3.util.connection.HAS_IPV6 = False
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# format jak u Googlebota: zgodny z przeglądarkowym, ale jawnie mówi, że to bot i czyj
UA = "Mozilla/5.0 (compatible; radar-przetargow/0.1; +https://github.com/XNizi/radar-przetargow)"

_session = requests.Session()
_session.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pl-PL,pl;q=0.9",
})
_last_call: dict[str, float] = {}
# serwery, o których wiemy (radar/systemy.py), że mają niepełny łańcuch certyfikatu; czytamy z nich tylko publiczne listy
WEAK_CERT: set[str] = set()

# minimalna przerwa między zapytaniami do tego samego hosta (sekundy)
DEFAULT_DELAY = 0.7


_lock = threading.Lock()


# polskie domeny "funkcjonalne" i regionalne drugiego poziomu: gmina.pl, com.pl, waw.pl ...
_PL_SLD = {"com", "net", "org", "edu", "gov", "info", "biz", "gmina", "powiat", "waw", "krakow", "wroc",
           "lodz", "poznan", "gda", "szczecin", "katowice", "lublin", "bialystok", "torun", "olsztyn",
           "rzeszow", "kielce", "opole", "zgora", "slask", "mazury", "pomorze", "malopolska", "wielkopolska",
           "podlasie", "warmia", "nysa", "bydgoszcz", "nom", "priv", "shop", "sklep", "media", "mil"}


def server_group(host: str) -> str:
    """Klucz "jednego serwera": wszystkie subdomeny tej samej domeny (np. *.bip.lubelskie.pl,
    *.edupage.org, *.nv.pl) zwykle stoją na jednym serwerze z limitem połączeń z jednego IP."""
    p = (host or "").lower().split(".")
    if len(p) >= 3 and p[-1] == "pl" and p[-2] in _PL_SLD:
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def _wait(host: str, delay: float) -> None:
    # rezerwujemy kolejny wolny termin dla serwera pod blokadą, żeby kilka wątków
    # nie uderzało w ten sam serwer naraz (bip.lubelskie.pl, edupage, szkolnastrona, finn itp.)
    host = server_group(host)
    with _lock:
        now = time.time()
        slot = max(now, _last_call.get(host, 0.0) + delay + random.uniform(0, 0.2))
        _last_call[host] = slot
    if slot > now:
        time.sleep(slot - now)


def get(url: str, *, params=None, delay: float = DEFAULT_DELAY, tries: int = 4,
        timeout: int = 40, expect_json: bool = False, with_url: bool = False, retry_403: bool = False,
        verify: bool = True):
    """retry_403=True: dla API, które przy zbyt szybkich zapytaniach chwilowo odpowiada 403 (np. BZP)."""
    host = requests.utils.urlparse(url).hostname or ""
    err = None
    for attempt in range(tries):
        _wait(host, delay)
        try:
            r = _session.get(url, params=params, timeout=timeout, **({} if verify and host not in WEAK_CERT else {"verify": False}))
            if r.status_code in (404, 410):
                # strony nie ma - ponawianie nic nie da
                raise RuntimeError(f"GET {url} nie powiódł się: HTTP {r.status_code}")
            if r.status_code == 403 and attempt >= 1 and not retry_403:
                # odmowa dostępu: jedna ponowna próba, potem odpuszczamy (nie dobijamy się)
                raise RuntimeError(f"GET {url} nie powiódł się: HTTP 403")
            if r.status_code in (429, 403, 502, 503, 504):
                err = f"HTTP {r.status_code}"
                time.sleep(min(60, 5 * (attempt + 1) ** 2))
                continue
            r.raise_for_status()
            if expect_json:
                return r.json()
            r.encoding = _encoding(r)
            return (r.text, r.url) if with_url else r.text
        except RuntimeError:
            raise
        except (requests.RequestException, ValueError) as e:
            err = _short_error(e)
            if _permanent(e):
                break  # brak domeny / zły certyfikat - ponawianie nic nie da
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET {url} nie powiódł się: {err}")


_META = re.compile(rb"<meta[^>]+charset=[\"']?\s*([\w-]+)", re.I)


def _encoding(r) -> str:
    """Gdy serwer nie poda kodowania, requests zakłada ISO-8859-1 i psuje polskie znaki.
    Wtedy: UTF-8, jeśli treść się w nim czyta; inaczej to, co mówi <meta>; inaczej zgadujemy."""
    if "charset" in r.headers.get("Content-Type", "").lower() and r.encoding:
        return r.encoding
    try:
        r.content.decode("utf-8")
        return "utf-8"
    except UnicodeDecodeError:
        pass
    m = _META.search(r.content[:4000])
    enc = m.group(1).decode("ascii", "ignore").lower() if m else ""
    if enc and enc not in ("utf-8", "utf8"):
        try:
            "".encode(enc)
            return enc
        except LookupError:
            pass
    return "utf-8" if enc else (r.apparent_encoding or "iso-8859-2")


def _permanent(e: Exception) -> bool:
    t = repr(e)
    return any(k in t for k in ("NameResolutionError", "Name or service not known", "nodename nor servname",
                                "SSLError", "CERTIFICATE_VERIFY_FAILED", "InvalidURL", "InvalidSchema",
                                "MissingSchema", "LocationParseError"))


def _short_error(e: Exception) -> str:
    """Krótki opis błędu z prawdziwą przyczyną (requests chowa ją na końcu długiego komunikatu)."""
    t = str(e)
    for k, label in (("NameResolutionError", "DNS: domena nie istnieje"), ("SSLError", "SSL: błąd certyfikatu"),
                     ("CERTIFICATE_VERIFY_FAILED", "SSL: błąd certyfikatu"),
                     ("ConnectTimeout", "timeout połączenia"), ("ReadTimeout", "timeout odczytu"),
                     ("Connection refused", "połączenie odrzucone"), ("RemoteDisconnected", "serwer zerwał połączenie"),
                     ("ConnectionResetError", "połączenie zresetowane"), ("TooManyRedirects", "pętla przekierowań")):
        if k in t or k in repr(e):
            return label
    return t[-200:]


def get_json(url: str, **kw):
    return get(url, expect_json=True, **kw)


def post_json(url: str, payload: dict, *, delay: float = DEFAULT_DELAY, tries: int = 3, timeout: int = 40):
    """POST z JSON-em (np. publiczne GraphQL), te same zasady tempa i ponawiania co get()."""
    host = requests.utils.urlparse(url).hostname or ""
    err = None
    for attempt in range(tries):
        _wait(host, delay)
        try:
            r = _session.post(url, json=payload, timeout=timeout, **({"verify": False} if host in WEAK_CERT else {}))
            if r.status_code in (404, 410, 403) and attempt >= (0 if r.status_code != 403 else 1):
                raise RuntimeError(f"POST {url} nie powiódł się: HTTP {r.status_code}")
            if r.status_code in (429, 403, 502, 503, 504):
                err = f"HTTP {r.status_code}"
                time.sleep(min(60, 5 * (attempt + 1) ** 2))
                continue
            r.raise_for_status()
            return r.json()
        except RuntimeError:
            raise
        except (requests.RequestException, ValueError) as e:
            err = _short_error(e)
            if _permanent(e):
                break
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"POST {url} nie powiódł się: {err}")


def get_bytes(url: str, *, delay: float = DEFAULT_DELAY, timeout: int = 40, max_mb: float = 6) -> bytes:
    """Plik (PDF, DOCX) z limitem rozmiaru, to samo tempo co get()."""
    host = requests.utils.urlparse(url).hostname or ""
    _wait(host, delay)
    try:
        with _session.get(url, timeout=timeout, stream=True) as r:
            r.raise_for_status()
            out = b""
            for part in r.iter_content(65536):
                out += part
                if len(out) > max_mb * 1e6:
                    raise RuntimeError(f"GET {url}: plik za duży")
            return out
    except requests.RequestException as e:
        raise RuntimeError(f"GET {url} nie powiódł się: {_short_error(e)}") from None
