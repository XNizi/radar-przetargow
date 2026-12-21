"""Własne domeny zamawiających, pod którymi stoją znane programy (e-zp.pawlowice.pl = FINN, zamowienia.olsztyn.eu = PZP...).

Adresy bierzemy z ogłoszeń BZP. Każdy nowy adres otwieramy raz i zapamiętujemy, co to za program
(state/systemy.json); nierozpoznane sprawdzamy ponownie po 30 dniach. Zbieracze danego programu biorą stąd adresy.
"""
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from urllib.parse import urlparse

from .http import WEAK_CERT, get

NAMES = {"marketplanet": "ezamawiajacy.pl (Marketplanet)", "finn": "finn", "eb2b": "eb2b",
         "pzp": "PZP (ZETO)", "asystent": "Asystent Postępowania"}
KNOWN = re.compile(r"(^|\.)(ezamowienia\.gov\.pl|platformazakupowa\.pl|ezamawiajacy\.pl|logintrade\.(net|pl)|"
                   r"eb2b\.com\.pl|proebiz\.com|sidaspzp\.pl|e-zp\.finn\.pl|smartpzp\.pl|postepowania\.pl|gov\.pl/web|"
                   r"e?-?propublico\.pl|szoz\.pl|facebook\.com)$", re.I)


def host_of(u: str | None) -> str | None:
    u = (u or "").strip().rstrip(".,;)")
    try:
        h = (urlparse(u if "://" in u else "https://" + u).hostname or "").lower()
    except ValueError:
        return None
    return h if "." in h and " " not in h and "@" not in u else None


def recognise(html: str, url: str) -> str | None:
    """Po czym poznajemy program - tylko pewne znaki, sama wzmianka o platformie na stronie nie wystarcza."""
    title = " ".join((re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I) or [None, ""])[1].split())
    if title == "FINN E-ZAMÓWIENIA PUBLICZNE":
        return "finn"
    if 'content="Platforma Zamówień Publicznych"' in html and "/dist/app.js" in html:
        return "pzp"
    if title == "Platforma Marketplanet" or (len(html) < 600 and "HomeServlet" in html):
        return "marketplanet"
    if title.startswith("eB2B - "):
        return "eb2b"
    return None


def _check(host: str, url: str) -> dict:
    out = {"sprawdzone": date.today().isoformat()}
    for u in (url.split("#")[0], f"https://{host}/"):
        try:
            try:
                html, final = get(u, delay=1.0, tries=1, timeout=25, with_url=True)
            except RuntimeError as e:
                if "SSL" not in str(e):
                    raise
                html, final = get(u, delay=1.0, tries=1, timeout=25, with_url=True, verify=False)
                out["slaby_cert"] = True
        except RuntimeError as e:
            out["error"] = str(e)[-120:]
            continue
        out.pop("error", None)
        s = recognise(html, final)
        if s:
            return {**out, "system": s, "host": host_of(final) or host}
    return out


def refresh(store, urls: list[str], log=print) -> int:
    """Rozpoznaje nowe adresy. Zwraca liczbę nowo rozpoznanych systemów."""
    st = store.state("systemy")
    old = (date.today() - timedelta(days=30)).isoformat()
    todo = {}
    for u in urls:
        h = host_of(u)
        if not h or KNOWN.search(h):
            continue
        e = st.get(h)
        if not e or (not e.get("system") and e.get("sprawdzone", "") < old):
            todo.setdefault(h, u if "://" in u else "https://" + u)
    n = 0
    with ThreadPoolExecutor(16) as ex:
        for h, r in zip(todo, ex.map(lambda x: _check(*x), todo.items())):
            st[h] = r
            n += bool(r.get("system"))
    WEAK_CERT.update(e["host"] for e in st.values() if e.get("slaby_cert") and e.get("host"))
    store.save_state("systemy", st)
    log(f"  systemy: nowych adresów {len(todo)}, rozpoznanych {n}; razem {sum(1 for e in st.values() if e.get('system'))}")
    return n


def hosts(store, system: str) -> list[str]:
    return sorted({e["host"] for e in store.state("systemy").values() if e.get("system") == system})


def own(store, system: str, urls: list[tuple[str, dict]]) -> dict[str, dict]:
    """host -> {buyer, key, urls} dla własnych adresów danego programu. Zamawiającego podajemy tylko wtedy,
    gdy adres ma jednego - pod zamowienia.um.warszawa.pl ogłaszają dziesiątki jednostek."""
    st = store.state("systemy")
    out = {h: {"buyers": {}, "urls": []} for h in hosts(store, system)}
    for u, b in urls:
        e = st.get(host_of(u) or "")
        if e and e.get("system") == system:
            o = out[e["host"]]
            o["urls"].append(u)
            if b.get("name"):
                o["buyers"][b.get("key") or b["name"]] = b
    for o in out.values():
        one = next(iter(o["buyers"].values())) if len(o["buyers"]) == 1 else {}
        o["buyer"], o["key"] = one.get("name"), one.get("key")
    return out


def name_of(store_state: dict, host: str) -> str | None:
    e = store_state.get(host) or store_state.get("www." + host) or store_state.get(host.removeprefix("www."))
    return NAMES.get((e or {}).get("system"))
