"""Wspólny klient HTTP: grzeczne tempo, ponowienia, jeden User-Agent."""
import random
import threading
import time

import requests

# format jak u Googlebota: zgodny z przeglądarkowym, ale jawnie mówi, że to bot i czyj
UA = "Mozilla/5.0 (compatible; radar-przetargow/0.1; +https://github.com/XNizi/radar-przetargow)"

_session = requests.Session()
_session.headers.update({
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "pl-PL,pl;q=0.9",
})
_last_call: dict[str, float] = {}

# minimalna przerwa między zapytaniami do tego samego hosta (sekundy)
DEFAULT_DELAY = 0.7


_lock = threading.Lock()


def _wait(host: str, delay: float) -> None:
    # rezerwujemy kolejny wolny termin dla hosta pod blokadą, żeby kilka wątków
    # nie uderzało w ten sam serwer naraz (edupage, szkolnastrona, finn itp.)
    with _lock:
        now = time.time()
        slot = max(now, _last_call.get(host, 0.0) + delay + random.uniform(0, 0.2))
        _last_call[host] = slot
    if slot > now:
        time.sleep(slot - now)


def get(url: str, *, params=None, delay: float = DEFAULT_DELAY, tries: int = 4,
        timeout: int = 40, expect_json: bool = False, with_url: bool = False):
    host = requests.utils.urlparse(url).hostname or ""
    err = None
    for attempt in range(tries):
        _wait(host, delay)
        try:
            r = _session.get(url, params=params, timeout=timeout)
            if r.status_code in (429, 403, 502, 503, 504):
                err = f"HTTP {r.status_code}"
                time.sleep(min(60, 5 * (attempt + 1) ** 2))
                continue
            r.raise_for_status()
            if expect_json:
                return r.json()
            r.encoding = r.encoding or r.apparent_encoding
            return (r.text, r.url) if with_url else r.text
        except (requests.RequestException, ValueError) as e:
            err = str(e)
            time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"GET {url} nie powiódł się: {err}")


def get_json(url: str, **kw):
    return get(url, expect_json=True, **kw)
