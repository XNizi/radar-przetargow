"""Rejestr zamawiających z oficjalnego spisu BIP (gov.pl/bip).

Drzewo podmiotów: https://aplikacje.gov.pl/app/bip-back/api/subjects?archive=false&parentId=ID
Karta podmiotu (adres BIP, NIP, województwo, powiat): https://www.gov.pl/web/bip<url>

Spis nie jest kompletny (nie wszystkie jednostki się zarejestrowały), ale to
najlepszy darmowy punkt startu. Braki uzupełnimy później innymi listami.
"""
import re
import time
from datetime import datetime, timezone


def _ts(v: str) -> datetime:
    """Czas z pliku stanu; stare zapisy nie mają strefy - traktujemy je jako UTC."""
    d = datetime.fromisoformat(v)
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)

from bs4 import BeautifulSoup

from .http import get, get_json

TREE = "https://aplikacje.gov.pl/app/bip-back/api/subjects"
CARD = "https://www.gov.pl/web/bip{}"

ROOT_GROUPS = {
    100012: "Samorząd Terytorialny",  # gminy, powiaty, województwa + ich jednostki
    100014: "Inne instytucje realizujące zadania publiczne",
}


def walk_tree(log=print):
    """Zwraca listę podmiotów (SUBJECT) z gałęzi ROOT_GROUPS, z przodkami."""
    out = []
    stack = [(gid, [name]) for gid, name in ROOT_GROUPS.items()]
    while stack:
        pid, path = stack.pop()
        js = get_json(TREE, params={"archive": "false", "parentId": pid}, delay=0.3)
        for n in js.get("list", []):
            npath = path + [n["name"]]
            if n.get("type") == "SUBJECT" and n.get("url"):
                out.append({"id": n["id"], "name": n["name"], "url": n["url"],
                            "path": " > ".join(path), "status": n.get("status")})
            if n.get("childCount"):
                stack.append((n["id"], npath))
        if len(out) and len(out) % 1000 < 50:
            log(f"  rejestr: drzewo {len(out)} podmiotów...")
    return out


_FIELD = re.compile(r"(Województwo|Powiat|Gmina|Miejscowość|NIP|REGON):\s*([^\n]+?)\s*(?=\n|$)")


def parse_card(html: str) -> dict:
    soup = BeautifulSoup(html, "lxml")
    main = soup.find("main") or soup
    text = main.get_text("\n")
    info = {}
    for k, v in _FIELD.findall(text):
        key = {"Województwo": "wojewodztwo", "Powiat": "powiat", "Gmina": "gmina",
               "Miejscowość": "city", "NIP": "nip", "REGON": "regon"}[k]
        info.setdefault(key, v.strip())
    if info.get("nip"):
        info["nip"] = re.sub(r"\D", "", info["nip"]) or None
    # link "Strona BIP" - pierwszy zewnętrzny link po tym napisie
    lab = main.find(string=re.compile(r"Strona BIP"))
    bip = None
    if lab:
        for a in lab.find_all_next("a", href=True, limit=5):
            if a["href"].startswith("http") and "gov.pl/web/bip" not in a["href"]:
                bip = a["href"].strip()
                break
    info["bip"] = bip
    return info


def build(store, log=print, refresh_days: int = 60, budget_min: float = 300):
    t0 = time.time()
    units = store.load_registry()
    tree = walk_tree(log)
    log(f"  rejestr: w spisie {len(tree)} podmiotów, w bazie {len(units)}")
    now = datetime.now(timezone.utc)
    fetched = 0
    for n in tree:
        if time.time() - t0 > budget_min * 60:
            log("  rejestr: koniec budżetu czasu, reszta w następnym przebiegu")
            break
        cur = units.get(n["id"])
        if cur and cur.get("card_at"):
            age = (now - _ts(cur["card_at"])).days
            if age < refresh_days:
                continue
        try:
            info = parse_card(get(CARD.format(n["url"]), delay=0.5))
        except RuntimeError as e:
            info = {"error": str(e)[:200]}
        rec = {**(cur or {}), **n, **info, "card_at": now.isoformat()[:19]}
        units[n["id"]] = rec
        fetched += 1
        if fetched % 200 == 0:
            store.save_registry(units)
            log(f"  rejestr: pobrano {fetched} kart")
    store.save_registry(units)
    log(f"  rejestr: pobrano {fetched} kart, razem {len(units)}")
    return units
