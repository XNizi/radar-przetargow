"""KOMPLETNOSC.md w repo danych: czy z każdego źródła mamy wszystko.

Trzy niezależne sprawdzenia:
  1. lista   - czy zbieracz doszedł do końca listy i ile pozycji podaje sama platforma (state/lista_*.json)
  2. zamawiający - ilu z nich nie odpowiedziało przy ostatnim zbieraniu
  3. BZP     - czy przetargi, które wg BZP toczą się na tej platformie, mamy w bazie (coverage)
"""
from datetime import date, datetime, timedelta, timezone

from .digest import SOURCE_NAMES

ORDER = ["bzp", "ted", "ezamowienia", "bk", "platformazakupowa", "ezamawiajacy", "logintrade", "eb2b", "josephine",
         "sidas", "finn", "pzp", "asystent"]


def write(store, cov: dict | None = None) -> None:
    today = date.today().isoformat()
    opened = {}
    for _, r in store._index.values():
        if r.get("kind") == "nowe" and not (r.get("ext") or {}).get("zakonczone") and (r.get("deadline") or "")[:10] >= today:
            opened[r["source"]] = opened.get(r["source"], 0) + 1
    from .coverage import COLLECTED
    by_src = {v[0]: (cov or {}).get("platformy", {}).get(k) for k, v in COLLECTED.items()}
    old = (datetime.now(timezone.utc) - timedelta(hours=36)).isoformat()[:19]
    rows, notes = [], []
    for s in ORDER:
        rep, c = store.state(f"lista_{s}"), by_src.get(s) or {}
        name = SOURCE_NAMES.get(s, s)
        if s == "bzp":
            lista = "każdy dzień do końca" if store.state("bzp").get("cofniete") else "brak starszych niż start radaru"
        elif not rep:
            lista = "brak danych"
        else:
            lista = f"{rep['odczytane']} z {rep['na_platformie']}" if rep.get("na_platformie") else \
                "do końca" if rep["do_konca"] else "⚠️ ucięta"
            if rep["kiedy"] < old:
                lista += f" (⚠️ z {rep['kiedy'][:10]})"
        bad = (rep or {}).get("bez_odpowiedzi") or []
        ten = f"{rep['zamawiajacych'] - len(bad)} z {rep['zamawiajacych']}" if rep and rep.get("zamawiajacych") else "–"
        bzp = f"{c['mamy']} z {c['bzp']} ({c['procent']}%)" if c.get("bzp") else "–"
        rows.append(f"| {name} | {opened.get(s, 0)} | {lista} | {ten} | {bzp} |")
        if bad:
            notes.append(f"- **{name}**, bez odpowiedzi: {', '.join(bad[:25])}{' …' if len(bad) > 25 else ''}")
        for b in c.get("braki") or []:
            notes.append(f"- **{name}**, jest w BZP, nie widzimy na platformie: [{' '.join((b['tytul'] or '').split())[:90]}]({b['bzp']}) – {b['zamawiajacy']}")
    L = [f"# Kompletność na {today}", "",
         "| Źródło | Otwartych w bazie | Lista przeczytana | Zamawiający, którzy odpowiedzieli | Sprawdzenie z BZP (14 dni) |",
         "|---|---|---|---|---|", *rows, "",
         "Platformy czasem nie pokazują przetargu na swojej publicznej liście, choć BZP tam odsyła. Taki przetarg i tak mamy z BZP.", ""]
    if notes:
        L += ["## Co się nie zgadza", "", *notes, ""]
    (store.root / "KOMPLETNOSC.md").write_text("\n".join(L), encoding="utf-8")
