"""Centralny Rejestr Umów (rejestrumow.gov.pl) - umowy jednostek publicznych od 1.07.2026.

Publiczna wyszukiwarka strony korzysta z API (to samo, co ładuje przeglądarka odwiedzającego):
  POST https://rejestrumow.gov.pl/api-dp/v1/agreements/search?offset=N&limit=50
       {"menuGlowne": {"przedmiotUmowy": "mebl", "dataPublikacjiOd": "2026-12-01", "dataPublikacjiDo": "..."}}
  -> {"content": [{idUmowy, nazwa (zamawiający), regon, dataZawarciaUmowy "dd.mm.rrrr",
                   wartoscPrzedmiotuUmowy, przedmiotUmowy, statusUmowy}], "totalElements": N, ...}
Wyszukiwarka zwraca najwyżej 10 000 wyników na zapytanie i 50 na stronę, dlatego idziemy oknami po kilka dni.

Do czego to służy: TEST POKRYCIA. Każda umowa na meble/wyposażenie to zamówienie, które ktoś wygrał.
Sprawdzamy, czy nasz radar miał to postępowanie, zanim umowę podpisano. Niezłapane pokazują,
gdzie są dziury (platforma, której nie znamy, albo ogłoszenie tylko na stronie urzędu) albo że zapytania nie było publicznie.
"""
import gzip
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .coverage import _norm, same_buyer, same_title
from .http import post_json

API = "https://rejestrumow.gov.pl/api-dp/v1/agreements/search"
START = date(2026, 7, 1)  # od tej daty jednostki publikują umowy

# Hasła szukane w przedmiocie umowy (wyszukiwarka dopasowuje fragment słowa).
KEYWORDS = ["mebl", "wyposaż", "krzes", "fotel", "kanap", "sofy", "sofa", "siedzis", "pufy", "szaf",
            "regał", "biurek", "biurka", "stołów", "stoły", "ławk", "tapicer", "zabudow"]

# Co naprawdę jest "nasze" - reszta (np. wyposażenie informatyczne) odpada.
_YES = re.compile(r"mebl|krzes|fotel|kanap|sof[aye]\b|siedzis|pufy?\b|szaf(?!a sterown)|rega[lł]|biur(ek|ka)\b|"
                  r"sto[lł](ow|y|ik)|[lł]awk|tapicer|zabud(ow|\.)|pierwsze(go)? wyposa|wyposa[zż]\w*(?:\s+\S+){0,4}?\s+(sal|pomieszcze|"
                  r"pracow|[sś]wietlic|klub|centrum|o[sś]rodk|budynk|lokal|domu|dom |szk[oó][lł]|przedszk|[zż][lł]ob|"
                  r"bibliotek|gabinet|pokoj|biur|inkubator|placów|stołów|internat|akademik|hotel|kuchni|jadal)", re.I)
_NO = re.compile(r"komputer|laptop|informaty|serwer|sieci lan|oprogramowan|samoch|pojazd|karetk|medyczn|"
                 r"laborator|stra[zż]|ratownicz|wojsk|policj|apteczk|odzie[zż]|mundur", re.I)

STORE = Path("registry") / "cru_umowy.jsonl.gz"


def furniture(subject: str) -> bool:
    s = subject or ""
    return bool(_YES.search(s)) and not _NO.search(s)


def _d(v: str | None) -> str | None:
    """'01.12.2026' -> '2026-12-01'"""
    m = re.match(r"(\d\d)\.(\d\d)\.(\d{4})", v or "")
    return f"{m[3]}-{m[2]}-{m[1]}" if m else None


def _search(body: dict, log=print):
    off = 0
    while True:
        data = post_json(f"{API}?offset={off}&limit=50", body, delay=2.0, tries=5, timeout=60)
        rows = data.get("content") or []
        yield from rows
        off += len(rows)
        if len(rows) < 50 or off >= min(data.get("totalElements") or 0, 10_000):
            if off >= 10_000:
                log(f"  cru: UWAGA okno ma ponad 10 000 wyników, część pominięta: {body}")
            return


def load(root) -> dict[str, dict]:
    p = Path(root) / STORE
    if not p.exists():
        return {}
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return {r["id"]: r for r in map(json.loads, fh) if r}


def save(root, rows: dict[str, dict]):
    p = Path(root) / STORE
    p.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(p, "wt", encoding="utf-8") as fh:
        for r in sorted(rows.values(), key=lambda x: (x.get("zawarta") or "", x["id"])):
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def collect(store, log=print, window_days: int = 7, overlap_days: int = 3) -> int:
    root = store.root
    st = store.state("cru")
    rows = load(root)
    last = st.get("published_to")
    since = (date.fromisoformat(last) - timedelta(days=overlap_days)) if last else START
    today = date.today()
    new = 0
    d = since
    while d <= today:
        to = min(d + timedelta(days=window_days - 1), today)
        for kw in KEYWORDS:
            body = {"menuGlowne": {"przedmiotUmowy": kw, "dataPublikacjiOd": d.isoformat(),
                                   "dataPublikacjiDo": to.isoformat()}}
            for c in _search(body, log=log):
                subj = " ".join((c.get("przedmiotUmowy") or "").split())
                if not furniture(subj):
                    continue
                rid = c["idUmowy"]
                if rid not in rows:
                    new += 1
                rows[rid] = {
                    "id": rid, "zamawiajacy": c.get("nazwa"), "regon": c.get("regon"),
                    "zawarta": _d(c.get("dataZawarciaUmowy")), "koniec": _d(c.get("dataZakonczeniaUmowy")),
                    "wartosc": c.get("wartoscPrzedmiotuUmowy"), "przedmiot": subj,
                    "status": c.get("statusUmowy"), "publikacja_od": rows.get(rid, {}).get("publikacja_od") or d.isoformat(),
                }
        log(f"  cru: {d}..{to} -> razem {len(rows)} umów (nowych {new})")
        save(root, rows)  # zapis po każdym oknie - przerwany przebieg nie traci pracy
        store.save_state("cru", {"last_run": datetime.now(timezone.utc).isoformat()[:19],
                                 "published_to": to.isoformat(), "umow": len(rows), "nowych": new})
        d = to + timedelta(days=1)
    return new


# ---------------------------------------------------------------- test pokrycia

_GENERIC = set(_norm("gmina miasto miejski miejska powiat powiatowy powiatowe starostwo urzad zespol szkol szkola "
                     "podstawowa przedszkole publiczne publiczna osrodek centrum dom pomocy spolecznej kultury "
                     "biblioteka samorzadowe samorzadowy panstwowa narodowe uniwersytet wojewodztwo") .split())


def _place_words(name: str) -> set[str]:
    return {w for w in _norm(name).split() if len(w) >= 4 and w not in _GENERIC and not w.isdigit()}


def _buyer_ok(a: str, b: str) -> bool:
    return same_buyer(a or "", b or "") or bool(_place_words(a) & _place_words(b))


_COMMON = set(_norm("dostawa dostawy dostawe zakup zakupu montaz montazem wraz wykonanie wyposazenia wyposazenie "
                    "mebli meble meblowego meblowe pomocy pomoce dydaktycznych ramach projektu zadania zadanie potrzeby "
                    "realizacji realizacja inwestycyjnego dotyczy przedmiotem zamowienia zamowienie czesc czesci "
                    "postepowanie zapytanie ofertowe ofertowego szkoly budynku obiektu nowego nowych pierwszego").split())


def _stems(t: str) -> set[str]:
    return {w[:5] for w in _norm(t).split() if len(w) >= 4 and not w.isdigit() and w not in _COMMON}


def _title_score(a: str, b: str) -> float:
    if same_title(a, b):
        return 1.0
    sa, sb = _stems(a), _stems(b)
    common = sa & sb
    if len(common) < 2:
        return 0.0
    return len(common) / min(len(sa), len(sb))


def _old_year(title: str, contract_day: str) -> bool:
    """Tytuł z rokiem sprzed dwóch lat (np. 'DGT.263.12.2020') to nie to postępowanie."""
    y = int(contract_day[:4])
    return any(2000 <= int(m) < y - 1 for m in re.findall(r"(?<!\d)(20\d\d)(?!\d)", title or ""))


def _load_view(root):
    p = Path(root) / "views" / "przetargi.jsonl.gz"
    if not p.exists():
        return []
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return [json.loads(x) for x in fh if x.strip()]


def test(store, log=print, start: str | None = None, lag_days: int = 14) -> dict:
    """Dla umów zawartych, gdy radar już działał, szuka w naszej bazie postępowania, które do nich doprowadziło.

    start: data, od której radar zbiera (domyślnie najwcześniejszy 'first_seen' w bazie);
    liczymy tylko umowy zawarte co najmniej lag_days po starcie, bo przetarg musiał wisieć wcześniej.
    """
    root = store.root
    umowy = load(root)
    view = _load_view(root)
    if not start:
        start = min((t.get("first_seen") or "9")[:10] for t in view) if view else date.today().isoformat()
    od = (date.fromisoformat(start) + timedelta(days=lag_days)).isoformat()
    cand = [u for u in umowy.values() if (u.get("zawarta") or "") >= od]
    idx: dict[str, list[dict]] = {}
    for t in view:
        for w in _place_words(t.get("buyer") or ""):
            idx.setdefault(w, []).append(t)
    out = []
    for u in sorted(cand, key=lambda x: x["zawarta"]):
        pool = {id(t): t for w in _place_words(u.get("zamawiajacy") or "") for t in idx.get(w, [])}.values()
        best, score = None, 0.0
        for t in pool:
            seen = (t.get("published") or t.get("first_seen") or "9")[:10]
            if seen > u["zawarta"] or not _buyer_ok(u.get("zamawiajacy"), t.get("buyer")):
                continue
            if _old_year(t.get("title"), u["zawarta"]):
                continue
            s = _title_score(u["przedmiot"], t.get("title") or "")
            if s > score:
                best, score = t, s
        hit = best if score >= 0.5 else None
        out.append({**u, "zlapane": bool(hit), "podobienstwo": round(score, 2),
                    "nasze": hit and {"tytul": hit.get("title"), "zrodla": [z["source"] for z in hit.get("zrodla", [])],
                                      "link": (hit.get("zrodla") or [{}])[0].get("url"), "termin": hit.get("deadline")}})
    n = len(out)
    hits = sum(1 for x in out if x["zlapane"])
    res = {"policzone": datetime.now(timezone.utc).isoformat()[:19], "radar_od": start, "umowy_od": od,
           "umow": n, "zlapane": hits, "procent": round(100 * hits / n, 1) if n else None,
           "wartosc": round(sum(x.get("wartosc") or 0 for x in out)),
           "wartosc_zlapana": round(sum(x.get("wartosc") or 0 for x in out if x["zlapane"])),
           "lista": out}
    (Path(root) / "state").mkdir(exist_ok=True)
    (Path(root) / "state" / "cru_test.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    (Path(root) / "TEST-POKRYCIA.md").write_text(markdown(res), encoding="utf-8")
    log(f"  test pokrycia: {hits}/{n} umów z {od} ({res['procent']}%)")
    return res


def _zl(v) -> str:
    return f"{v:,.0f}".replace(",", " ") + " zł" if v is not None else "?"


def markdown(res: dict) -> str:
    L = ["# Test pokrycia – rejestr umów", "",
         f"Policzone: {res['policzone']} UTC. Radar zbiera od {res['radar_od']}; liczymy umowy na meble/wyposażenie "
         f"zawarte od {res['umowy_od']} (czyli takie, których przetarg musiał wisieć, gdy już zbieraliśmy).", ""]
    if not res["umow"]:
        L += ["Jeszcze nie ma takich umów – jednostki mają 30 dni na publikację. Pierwsze wyniki za 1–3 tygodnie."]
        return "\n".join(L) + "\n"
    L += [f"**Złapane: {res['zlapane']} z {res['umow']} umów ({res['procent']}%)**, "
          f"wartościowo {_zl(res['wartosc_zlapana'])} z {_zl(res['wartosc'])}.", "",
          "Niezłapane to albo dziura w radarze (platforma lub strona urzędu, której nie czytamy), albo zapytanie wysłane "
          "tylko do wybranych firm. Przy dużych kwotach (powyżej ~160 tys. brutto) przetarg musiał być w BZP – "
          "taki brak to prawie na pewno nasze błędne dopasowanie.", "",
          "## Niezłapane", "", "| Zawarta | Zamawiający | Wartość | Przedmiot |", "|---|---|---|---|"]
    for x in sorted((x for x in res["lista"] if not x["zlapane"]), key=lambda x: -(x.get("wartosc") or 0)):
        L.append(f"| {x['zawarta']} | {x['zamawiajacy']} | {_zl(x.get('wartosc'))} | {x['przedmiot'][:120]} |")
    L += ["", "## Złapane", "", "| Zawarta | Zamawiający | Wartość | Nasze źródła |", "|---|---|---|---|"]
    for x in sorted((x for x in res["lista"] if x["zlapane"]), key=lambda x: -(x.get("wartosc") or 0)):
        L.append(f"| {x['zawarta']} | {x['zamawiajacy']} | {_zl(x.get('wartosc'))} | {', '.join(x['nasze']['zrodla'])} |")
    return "\n".join(L) + "\n"
