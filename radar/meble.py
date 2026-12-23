"""Krótka lista dla firmy meblowej: MEBLE.md w repo danych (zawsze najświeższa, nadpisywana).

Bierze z widoku po deduplikacji tylko przetargi AKTUALNE i dzieli je na dwie grupy:
  meble       - meble, krzesła, kanapy, tapicerka (słowo w tytule albo główny kod CPV)
  wyposazenie - szersze "wyposażenie" szkół, świetlic, żłobków, domów kultury (meble bywają częścią)
"Nowe" = przetarg, którego nie było na poprzedniej dziennej liście (state/meble.json).
"""
import gzip
import json
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .coverage import _norm, same_buyer

_MEBLE = re.compile(
    r"\bmebl|\bkrzes(e[łl]|[łl])|\bfotel|\bkanap(?!k|ek)|\bsof(a|y|ę|ą)\b|\btapicer|\bsiedzisk|\bpuf(a|y|ów|ami)?\b|"
    r"\brega[łl]|\bszaf(a|y|ę|ek|ki|)\b|\bbiur(ek|ka|ko)\b|\bsto[łl](y|ów)\b|\bstolik|\b[łl]aw(ek|ki|ka)\b", re.I)
# słowo pasuje, ale to nie dostawa mebli
_NIE_MEBLE = re.compile(
    r"ga[łl]k|zszywk|odpad|sprz[ąa]tani|prani[ae]|czyszczeni|us[łl]ug\w* transport|przeprowadz|koncert|"
    r"sprzeda[żz] (zb[ęe]dn|u[żz]ywan)|szaf\w* (ch[łl]odn|sterown|rack|serwer|telein|teletech|elektr|rozdziel|o[śs]wietl|"
    r"zasilaj|gazow|hydrant|suszarnicz)|foteli? (dentyst|stomatolog|ginekolog|zabiegow|do dializ|operator)|"
    r"przeciwpo[żz]ar|^za[łl][ąa]cznik|m[łl]ynek|operac(ji|yjn)|ozonuj|klimatyzowan|termostat|napi[ęe]ci|klamk|pod[łl]okietnik|utylizac|wyw[óo]z|w[óo]zk|"
    r"basen|skaner|drukar|fotograf|uzbrojeni|akustyczn\w* wolno|audio|stoisk|ma[łl]ej architektury|"
    r"dokumentacji projektow|wzornicz|fotelik|odwodnieni|kanalizac|termomoderni|podr[ęe]cznik", re.I)
_SPEC = re.compile(r"medyczn|laborator|warsztatow|materaca|histopat|preparat", re.I)
_WYPOS = re.compile(r"wyposa[żz]", re.I)
_MIEJSCE = re.compile(
    r"szk[oó][łl]|przedszkol|[żz][łl]ob|klub|[śs]wietlic|senior|bibliote|kultur|o[śs]rod|centrum|pracown|\bsal[ai]?\b|"
    r"internat|bursa|hotel|akademik|dom(u|ów)? |mieszka|biur|pomieszcze|budynk|siedzib|recepcj|sto[łl][óo]w|szatni|"
    r"poradni|urz[ęe]d|s[ąa]d(u|zie)|komend", re.I)
_NIE_WYPOS = re.compile(
    r"komputer|informaty|serwer|\bict\b|\btik\b|telefon|monitor|multimed|oprogramow|samoch|pojazd|autobus|karetk|"
    r"medyczn|diagnost|tomograf|laborator|ratownic|stra[żz]a|umundur|osobist|ochron\w* ludno|obron\w* cywil|"
    r"odpad|kruszyw|robot\w* budowl|przebudow|rozbudow|\bbudow|remont|moderniz|termo|pralnic|sprz[ąa]t|plac\w* zabaw|"
    r"si[łl]own|dydaktyczn\w* do zaj[ęe]|robotyk|kuchni|kuchenn|gastronom|agd|wynaj|najem|konserwac|przegl[ąa]d", re.I)
_CPV_MEBLE = ("39100000", "3911", "3912", "3913", "3914", "3915", "50850")


def group(t: dict) -> str | None:
    """'meble', 'wyposazenie' albo None."""
    title = t.get("title") or ""
    cpv = re.findall(r"\b(\d{8})\b", str(t.get("cpv") or ""))
    main = cpv[0] if cpv else ""
    if _NIE_MEBLE.search(title):
        return None
    if _MEBLE.search(title):
        return "wyposazenie" if _SPEC.search(title) else "meble"
    if main.startswith(_CPV_MEBLE) and not _NIE_WYPOS.search(title):
        return "meble"
    if _WYPOS.search(title) and _MIEJSCE.search(title) and not _NIE_WYPOS.search(title) \
            and not main.startswith(("45", "71", "33", "30", "38")):
        return "wyposazenie"
    return None


def _same(a: dict, b: dict) -> bool:
    """To samo postępowanie pokazane dwa razy (tylko na potrzeby listy - danych nie ruszamy)."""
    da, db = (a.get("deadline") or "")[:10], (b.get("deadline") or "")[:10]
    if da and db and da != db:
        return False
    ta, tb = _norm(a.get("title") or ""), _norm(b.get("title") or "")
    buyer = same_buyer(a.get("buyer") or "", b.get("buyer") or "")
    if ta == tb and buyer:
        return True
    if {z["source"] for z in a["zrodla"]} & {z["source"] for z in b["zrodla"]}:
        return False  # jedno źródło nie powtarza przetargu pod innym tytułem - to osobne postępowania
    short = min(len(ta), len(tb))
    return bool(da and db) and (ta in tb or tb in ta) and (short >= 45 or (short >= 20 and buyer))


def _expired(t: dict, now: str) -> bool:
    d = (t.get("deadline") or "").replace(" ", "T")
    return len(d) >= 16 and d[11:16] != "00:00" and d[:16] < now


def pick(view: list[dict], now: str | None = None) -> dict[str, list[dict]]:
    """now - czas polski 'RRRR-MM-DDTGG:MM' (terminy w źródłach też są w czasie polskim)."""
    now = now or datetime.now(ZoneInfo("Europe/Warsaw")).strftime("%Y-%m-%dT%H:%M")
    out = {"meble": [], "wyposazenie": []}
    kept: list[dict] = []
    for t in view:
        g = group(t) if t.get("aktualny") else None
        if not g or _expired(t, now):
            continue
        twin = next((k for k in kept if _same(k, t)), None)
        if twin:
            for f in ("deadline", "province"):
                twin[f] = twin.get(f) or t.get(f)
            twin["zrodla"] = twin["zrodla"] + t["zrodla"]
            continue
        t = dict(t)
        kept.append(t)
        out[g].append(t)
    for rows in out.values():
        rows.sort(key=lambda t: ((t.get("deadline") or "9999").replace(" ", "T"), t.get("title") or ""))
    return out


def _cell(v, n: int) -> str:
    v = " ".join(str(v or "").split()).replace("|", "/").replace("[", "(").replace("]", ")")
    return v if len(v) <= n else v[:n].rstrip() + "…"


def _table(rows: list[dict]) -> list[str]:
    if not rows:
        return ["Brak.", ""]
    out = ["| Termin | Co | Zamawiający | Województwo |", "|---|---|---|---|"]
    for t in rows:
        term = (t.get("deadline") or "")[:16].replace("T", " ").replace(" 00:00", "") or "brak daty"
        if t.get("termin_inny"):
            term += f" (inne źródło: {t['termin_inny']})"
        url = next((z["url"] for z in t["zrodla"] if z.get("url")), "")
        out.append(f"| {term} | [{_cell(t.get('title'), 140)}]({url}) | {_cell(t.get('buyer'), 60)} | "
                   f"{t.get('province') or '?'} |")
    return out + [""]


def write(store, log=print, today: date | None = None) -> dict:
    today = (today or datetime.now(ZoneInfo("Europe/Warsaw")).date()).isoformat()
    p = store.root / "views" / "przetargi.jsonl.gz"
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        picked = pick([json.loads(x) for x in fh if x.strip()])
    st = store.state("meble")
    shown: dict[str, str] = st.get("pokazane", {})
    first_run = not shown
    fresh = {"meble": [], "wyposazenie": []}
    for g, rows in picked.items():
        for t in rows:
            ids = [z["id"] for z in t["zrodla"]]
            day = min((shown[i] for i in ids if i in shown), default=None)
            if day is None:
                # pierwsze uruchomienie: "nowe" są tylko te, które radar zobaczył dzisiaj
                day = (t.get("first_seen") or today)[:10] if first_run else today
            for i in ids:
                shown.setdefault(i, day)
            if day == today:
                fresh[g].append(t)
    store.save_state("meble", {"pokazane": shown})
    n = {g: len(r) for g, r in picked.items()}
    L = [f"# Meble – przetargi na {today}", "",
         f"**Nowe dziś: {len(fresh['meble'])} na meble i {len(fresh['wyposazenie'])} na wyposażenie.** "
         f"Wszystkich otwartych: {n['meble']} + {n['wyposazenie']}.", "",
         "## Nowe dziś: meble i tapicerka", "", *_table(fresh["meble"]),
         "## Nowe dziś: wyposażenie (sprawdź, czy są meble)", "", *_table(fresh["wyposazenie"]),
         "## Wszystkie otwarte: meble i tapicerka", "", *_table(picked["meble"]),
         "## Wszystkie otwarte: wyposażenie", "", *_table(picked["wyposazenie"]),
         "*„Brak daty” – źródło nie podało terminu na liście, trzeba wejść w link.*", ""]
    bip = store.root / "views" / "meble-bip.md"     # sekcja z BIP-ów, pisze ją osobny przebieg (bip.yml)
    if bip.exists():
        L.append(bip.read_text(encoding="utf-8"))
    (store.root / "MEBLE.md").write_text("\n".join(L), encoding="utf-8")
    log(f"meble: otwartych {n}, nowych { {g: len(r) for g, r in fresh.items()} }")
    return {"otwarte": n, "nowe": {g: len(r) for g, r in fresh.items()}}
