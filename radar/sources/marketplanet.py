"""ezamawiajacy.pl (Marketplanet) - ok. 850 zamawiających, każdy na swojej subdomenie.

Publiczne listy (bez logowania), renderowane po stronie serwera:
  /pn/<slug>/demand/notice/public/current/list    postępowania PZP (bywa: publicpzp)
  /pn/<slug>/demand/notice/lowcost/current/list   postępowania wyłączone z PZP (małe zapytania)
  /pn/<slug>/demand/notice/research/current/list  badanie rynku / szacowanie wartości
Parametry: GD_pagesize=100, GD_sortCol=5 (data publikacji), GD_sortOrder=desc.
Wiersz: <tr class="dataRow" id="<id postępowania>">, kolumny wg <th data-mpgrid-id>.
"""
import os
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ..classify import classify_title
from ..http import get
from ..systemy import own

LISTS = {
    "public": "PZP", "publicpzp": "PZP",
    "lowcost": "poza PZP", "research": "badanie rynku",
}
_PN = re.compile(r"/pn/([^/\"'?#]+)/")


def tenant(url: str) -> tuple[str, str | None] | None:
    """(host, slug) z adresu platformy zamawiającego."""
    if not url:
        return None
    url = url.replace("ą", "a")  # literówka z ogłoszeń: "ezamawiający.pl"
    p = urlparse(url if "://" in url else "https://" + url)
    h = (p.hostname or "").lower()
    if h.startswith("www."):
        h = h[4:]  # www.muzeumwarszawy.ezamawiajacy.pl -> muzeumwarszawy.ezamawiajacy.pl
    if not h.endswith(".ezamawiajacy.pl"):
        return None
    m = _PN.search(p.path + "/")
    return h, (m.group(1) if m else None)


def parse_list(html: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    cols = [th.get("data-mpgrid-id") for th in soup.select("th[data-mpgrid-id]")]
    out = []
    for tr in soup.select("tr.dataRow"):
        cells = [" ".join(td.get_text(" ").split()) for td in tr.find_all("td")]
        row = {c: cells[i] for i, c in enumerate(cols) if c and i < len(cells)}
        row["id"] = tr.get("id")
        if row["id"]:
            out.append(row)
    return out


def menu_lists(html: str, slug: str) -> list[str]:
    """Rodzaje list dostępne u zamawiającego (z menu strony)."""
    found = []
    for m in re.finditer(rf"/pn/{re.escape(slug)}/demand/notice/([a-z]+)/current/list", html):
        if m.group(1) in LISTS and m.group(1) not in found:
            found.append(m.group(1))
    return found or ["public", "lowcost"]


def notice_url(host: str, slug: str, notice_id) -> str:
    """Karta ogłoszenia. Id z listy to numer OGŁOSZENIA - inny niż numer postępowania z adresów
    /demand/<nr>/notice/public/details podawanych w BZP (tamten wzór z naszym id daje ekran logowania).
    Dla list lowcost i research też jest "public" (/lowcost/<id>/details zwraca 404)."""
    return f"https://{host}/pn/{slug}/demand/notice/public/{notice_id}/details"


def _dt(s: str | None):
    if not s:
        return None
    m = re.search(r"(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?", s)
    return f"{m.group(1)}T{m.group(2) or '00:00'}:00" if m else None


def collect(store, platform_urls: list[tuple[str, dict]], log=print, budget_min: float = 60):
    """platform_urls: [(adres platformy, dane zamawiającego)]."""
    t0 = time.time()
    st = store.state("marketplanet")
    tenants = st.setdefault("tenants", {})
    for url, b in platform_urls:
        t = tenant(url)
        if not t:
            continue
        host, slug = t
        cur = tenants.setdefault(host, {"slug": None, "buyer": b.get("name"), "nip": b.get("key")})
        if slug and not cur.get("slug"):
            cur["slug"] = slug
    for host, o in own(store, "marketplanet", platform_urls).items():  # własne domeny (zamowienia.um.warszawa.pl)
        cur = tenants.setdefault(host, {"slug": None, "buyer": o["buyer"], "nip": o["key"]})
        if not cur.get("slug"):
            cur["slug"] = next((m.group(1) for m in map(_PN.search, o["urls"]) if m), None)
    for h in list(tenants):  # www.x.ezamawiajacy.pl to ten sam zamawiający co x.ezamawiajacy.pl
        if h.endswith(".ezamawiajacy.pl") and (h.startswith(("www.", "demo.")) or h.count(".") > 2):
            tenants.pop(h)
    todo = sorted(tenants.items())
    cursor = st.get("cursor", 0) % max(1, len(todo))
    order = todo[cursor:] + todo[:cursor]
    if os.environ.get("TYLKO_WLASNE"):  # próba bez zapisu: same własne domeny
        order = [x for x in todo if not x[0].endswith(".ezamawiajacy.pl")]
    new = done = 0
    opened, failed = set(), []
    log(f"  ezamawiajacy: {len(todo)} zamawiających, start od #{cursor}")
    for host, cur in order:
        if time.time() - t0 > budget_min * 60:
            log("  ezamawiajacy: koniec budżetu czasu")
            break
        done += 1
        try:
            if not cur.get("slug"):
                html = get(f"https://{host}/", delay=1.0)
                m = _PN.search(html)
                if not m and "HomeServlet" in html:
                    # starsza wersja platformy: strona główna tylko przekierowuje na servlet/HomeServlet
                    html = get(f"https://{host}/servlet/HomeServlet", delay=1.0)
                    m = _PN.search(html)
                if not m:
                    cur["error"] = "nie znaleziono ścieżki /pn/"
                    failed.append(host)
                    continue
                cur["slug"] = m.group(1)
                cur["lists"] = menu_lists(html, cur["slug"])
                cur.pop("error", None)
            slug = cur["slug"]
            if not cur.get("lists"):
                html = get(f"https://{host}/pn/{slug}/demand/notice/public/current/list", delay=1.0)
                cur["lists"] = menu_lists(html, slug)
            for kind in cur["lists"]:
                rows, ids = [], set()
                for start in range(0, 1000, 100):
                    html = get(f"https://{host}/pn/{slug}/demand/notice/{kind}/current/list",
                               params={"GD_pagesize": 100, "GD_sortCol": 5, "GD_sortOrder": "desc",
                                       **({"GD_pagestart": start} if start else {})}, delay=1.0)
                    part = [r for r in parse_list(html) if r["id"] not in ids]
                    ids |= {r["id"] for r in part}
                    rows += part
                    if len(part) < 100:
                        break
                opened.update(f"{host}:{i}" for i in ids)
                for r in rows:
                    title = r.get("name") or ""
                    url = notice_url(host, slug, r["id"])
                    if store.upsert({
                        "id": f"mp:{host}:{r['id']}", "source": "ezamawiajacy",
                        "kind": classify_title(title), "title": title,
                        "buyer": r.get("organization") or cur.get("buyer"), "buyer_nip": cur.get("nip"),
                        "published": _dt(r.get("publicationDate")),
                        "deadline": _dt(r.get("stageEndDate") or r.get("offerDeadline") or r.get("offerDeadlineDate") or
                                        next((v for k, v in r.items() if "deadline" in k.lower()), None)),
                        "url": url, "docs_url": url,
                        "ext": {"lista": LISTS.get(kind), "numer": r.get("number"),
                                "tryb": r.get("realizationType"), "rodzaj": r.get("type")},
                    }):
                        new += 1
            cur.pop("error", None)
        except RuntimeError as e:
            cur["error"] = str(e)[:160]
            failed.append(host)
    st["cursor"] = (cursor + done) % max(1, len(todo))
    st["last_run"] = datetime.now(timezone.utc).isoformat()[:19]
    store.save_state("marketplanet", st)
    failed += [h for h, _ in order[done:]]
    store.report("ezamawiajacy", len(opened), zrodel=len(order), bledy=failed)
    log(f"  ezamawiajacy: sprawdzono {done}, nowych {new}, z błędem {sum(1 for c in tenants.values() if c.get('error'))}")
    return new
