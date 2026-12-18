"""Wspólny klient HTTP: grzeczne tempo, ponowienia, jeden User-Agent."""
import random
import time

import requests

UA = "radar-przetargow/0.1 (+https://github.com/XNizi/radar-przetargow)"

_session = requests.Session()
_session.headers.update({"User-Agent": UA, "Accept-Language": "pl-PL,pl;q=0.9"})
_last_call: dict[str, float] = {}

# minimalna przerwa między zapytaniami do tego samego hosta (sekundy)
DEFAULT_DELAY = 0.7


def _wait(host: str, delay: float) -> None:
    last = _last_call.get(host, 0.0)
    gap = time.time() - last
    if gap < delay:
        time.sleep(delay - gap + random.uniform(0, 0.2))
    _last_call[host] = time.time()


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
