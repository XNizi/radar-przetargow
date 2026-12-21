"""Pełna lista zamawiających z historii BZP.

Każde ogłoszenie w BZP ma dane zamawiającego: nazwę, NIP/REGON, adres, rodzaj
oraz adres strony internetowej (często BIP albo profil na platformie zakupowej)
i adres platformy, na której prowadzi postępowania. Przechodząc ogłoszenia
wstecz zbieramy więc wszystkich aktywnych zamawiających w Polsce.

Wynik:
  registry/buyers.jsonl   jeden zamawiający na linię (klucz: NIP/REGON)
  registry/hosts.md       które systemy/platformy są najczęstsze (plan parserów)
"""
import json
import re
import time
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from .http import get_json

API = "https://ezamowienia.gov.pl/mo-board/api/v1/notice"
TYPES = ["ContractNotice", "SmallContractNotice"]

_WWW = re.compile(r"Adres strony internetowej zamawiającego:\s*(\S+)")
_PLATFORM = re.compile(r"Adres strony internetowej prowadzonego postępowania:?\s*(\S+)")
_KIND = re.compile(r"Rodzaj zamawiającego:\s*(.+?)\s+\d\.\d+\.?\)")
_ACTIVITY = re.compile(r"Przedmiot działalności zamawiającego:\s*(.+?)\s+(?:SEKCJA|\d\.\d+\.?\))")


def _url(u: str | None) -> str | None:
    if not u:
        return None
    u = u.strip().rstrip(".,;)")
    if not re.search(r"\w\.\w", u):
        return None
    return u if "://" in u else "https://" + u


def host_of(u: str | None) -> str | None:
    if not u:
        return None
    h = (urlparse(u).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h or None


# grupowanie hostów w "systemy": platformy zakupowe i popularne systemy BIP
SYSTEMS = [
    ("platformazakupowa.pl", r"platformazakupowa\.pl$"),
    ("e-Zamówienia", r"ezamowienia\.gov\.pl$"),
    ("ezamawiajacy.pl (Marketplanet)", r"ezamawiajacy\.pl$"),
    ("logintrade", r"logintrade\.(net|pl)$"),
    ("smartpzp", r"smartpzp\.pl$"),
    ("eb2b", r"eb2b\.com\.pl$"),
    ("e-ProPublico", r"e-propublico\.pl$"),
    ("ProEbiz (Josephine)", r"proebiz\.com$"),
    ("SIDAS PZP", r"sidaspzp\.pl$"),
    ("BIP gov.pl", r"(^|\.)gov\.pl$"),
    ("bip.info.pl", r"bip\.info\.pl$"),
    ("madkom", r"madkom\.pl$"),
    ("finn", r"finn\.pl$"),
    ("Asystent Postępowania", r"^asystent\.postepowania\.pl$"),
    ("naszbip", r"naszbip\.pl$"),
    ("4bip", r"4bip\.pl$"),
    ("bipdlaszkol", r"bipdlaszkol\.pl$"),
    ("biuletyn.net", r"biuletyn\.net$"),
    ("idcom-jst", r"idcom-jst\.pl$"),
    ("wojewódzki BIP", r"^bip\.(malopolska|lubelskie|slaskie|podkarpackie|warmia\.mazury|wrotapodlasia|pomorskie|kujawsko-pomorskie|wielkopolskie|lodzkie)\.pl$|bip\.[a-z-]+\.pl$"),
]


def system_of(h: str | None) -> str:
    if not h:
        return "brak"
    for name, rx in SYSTEMS:
        if re.search(rx, h):
            return name
    return "inne/własna domena"


def parse_body(html: str) -> dict:
    text = " ".join(BeautifulSoup(html, "lxml").get_text(" ").split())
    out = {}
    for key, rx in (("www", _WWW), ("platform", _PLATFORM)):
        m = rx.search(text)
        if m:
            out[key] = _url(m.group(1))
    m = _KIND.search(text)
    if m:
        out["kind"] = m.group(1)[:160]
    m = _ACTIVITY.search(text)
    if m:
        out["activity"] = m.group(1)[:120]
    return out


def collect(store, log=print, budget_min: float = 60, max_days_back: int = 365):
    t0 = time.time()
    path = store.root / "registry" / "buyers.jsonl"
    buyers = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                b = json.loads(line)
                buyers[b["key"]] = b
    st = store.state("buyers")
    # idziemy wstecz od wczoraj; potem codziennie dokładamy tylko nowe dni
    oldest_done = date.fromisoformat(st["oldest_done"]) if st.get("oldest_done") else date.today()
    newest_done = date.fromisoformat(st["newest_done"]) if st.get("newest_done") else date.today() - timedelta(days=1)
    days = [newest_done + timedelta(days=i) for i in range(1, (date.today() - newest_done).days + 1)]
    limit = date.today() - timedelta(days=max_days_back)
    d = oldest_done - timedelta(days=1)
    while d >= limit:
        days.append(d)
        d -= timedelta(days=1)
    notices = 0
    for day in days:
        if time.time() - t0 > budget_min * 60:
            log("  zamawiający: koniec budżetu czasu, dokończę w następnym przebiegu")
            break
        ds = day.isoformat()
        for t in TYPES:
            after = ""
            while True:
                params = {"NoticeType": t, "PublicationDateFrom": ds, "PublicationDateTo": ds, "PageSize": 100}
                if after:
                    params["SearchAfter"] = after
                batch = get_json(API, params=params, delay=0.8)
                for n in batch:
                    notices += 1
                    key = (n.get("organizationNationalId") or n.get("organizationName") or "").replace("-", "").strip()
                    if not key:
                        continue
                    b = buyers.get(key) or {"key": key, "notices": 0}
                    b["notices"] += 1
                    b["name"] = n.get("organizationName") or b.get("name")
                    b["city"] = n.get("organizationCity") or b.get("city")
                    b["province"] = n.get("organizationProvince") or b.get("province")
                    b["last"] = max(b.get("last") or "", (n.get("publicationDate") or "")[:10])
                    if n.get("htmlBody") and (not b.get("www") or not b.get("platform")):
                        info = parse_body(n["htmlBody"])
                        for k, v in info.items():
                            if v and not b.get(k):
                                b[k] = v
                    buyers[key] = b
                if len(batch) < 100:
                    break
                after = batch[-1]["objectId"]
        if day > newest_done:
            newest_done = day
        if day < oldest_done:
            oldest_done = day
    st.update({"oldest_done": oldest_done.isoformat(), "newest_done": newest_done.isoformat()})
    store.save_state("buyers", st)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for k in sorted(buyers):
            fh.write(json.dumps(buyers[k], ensure_ascii=False, sort_keys=True) + "\n")
    tmp.replace(path)
    write_hosts_report(store, buyers)
    log(f"  zamawiający: {notices} ogłoszeń, razem {len(buyers)} zamawiających, "
        f"zakres {oldest_done}..{newest_done}")
    return len(buyers)


def write_hosts_report(store, buyers: dict):
    www_sys = Counter(system_of(host_of(b.get("www"))) for b in buyers.values())
    plat_sys = Counter(system_of(host_of(b.get("platform"))) for b in buyers.values())
    www_hosts = Counter(host_of(b.get("www")) for b in buyers.values() if b.get("www"))
    lines = ["# Zamawiający wg systemów", "", f"Zamawiających: {len(buyers)}", "",
             "## Gdzie prowadzą postępowania (adres platformy)", "", "| System | Zamawiających |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in plat_sys.most_common()]
    lines += ["", "## Strona internetowa zamawiającego", "", "| System | Zamawiających |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in www_sys.most_common()]
    lines += ["", "## Najczęstsze hosty stron zamawiających (top 60)", "", "| Host | Zamawiających |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in www_hosts.most_common(60)]
    (store.root / "registry" / "hosts.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
