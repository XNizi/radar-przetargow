"""Dzienne zestawienie nowych ogłoszeń (Markdown w repo z danymi)."""
import gzip
import json
from datetime import date

SOURCE_NAMES = {
    "bzp": "Biuletyn Zamówień Publicznych",
    "ted": "TED (przetargi unijne)",
    "ezamowienia": "Platforma e-Zamówienia",
    "bk": "Baza Konkurencyjności",
    "platformazakupowa": "platformazakupowa.pl",
    "logintrade": "Logintrade", "josephine": "ProEbiz (Josephine)", "eb2b": "eB2B", "sidas": "SIDAS PZP", "finn": "FINN e-ZP", "pzp": "PZP (ZETO)", "asystent": "Asystent Postępowania", "ezamawiajacy": "ezamawiajacy.pl (Marketplanet)",
}


def _cell(text, n: int) -> str:
    """Tekst do komórki tabeli: bez enterów i pionowych kresek."""
    t = " ".join(str(text or "").split()).replace("|", "/")
    return t[:n] + ("…" if len(t) > n else "")


def _open(rec: dict, today: str) -> bool:
    dl = (rec.get("deadline") or "")[:10]
    return not dl or dl >= today


def _current_ids(store) -> set[str] | None:
    """Id ogłoszeń, które widok po deduplikacji uznał za aktualne (bez staroci zebranych pierwszy raz)."""
    p = store.root / "views" / "przetargi.jsonl.gz"
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8") as fh:
        return {z["id"] for t in map(json.loads, fh) if t["aktualny"] for z in t["zrodla"]}


def write(store, filters=None, summary=None, failed=None, coverage=None) -> str:
    today = date.today().isoformat()
    # drugie zbieranie tego samego dnia nie może skasować z listy tego, co znalazło pierwsze
    fresh = {r["id"]: r for _, r in store._index.values() if (r.get("first_seen") or "")[:10] == today}
    fresh.update((r["id"], r) for r in store.new_records())
    recs = [r for r in fresh.values() if r["kind"] == "nowe" and _open(r, today)]
    current = _current_ids(store)
    if current is not None:
        recs = [r for r in recs if r["id"] in current]
    # to samo postępowanie z BZP i z listy platformy e-Zamówienia pokazujemy raz
    bzp_tenders = {(r.get("ext") or {}).get("tenderId") for r in recs if r["source"] == "bzp"}
    recs = [r for r in recs if not (r["source"] == "ezamowienia"
                                    and r["id"].split(":", 1)[1] in bzp_tenders)]
    if filters:
        recs = [r for r in recs if filters(r)]
    recs.sort(key=lambda r: (r["source"], r.get("deadline") or "9999"))
    lines = [f"# Nowe ogłoszenia {today}", "",
             f"Nowych i aktualnych ze wszystkich branż: **{len(recs)}**.", "",
             "- [Lista dla firmy meblowej](../MEBLE.md)", f"- [Pełna lista z dziś](pelne/{today}.md)", ""]
    if summary is not None or failed:
        lines += ["## Stan źródeł", "", "| Źródło | Nowych rekordów | Stan |", "|---|---|---|"]
        for src in list(summary or {}) + [f for f in (failed or []) if f not in (summary or {})]:
            ok = src not in (failed or [])
            lines.append(f"| {SOURCE_NAMES.get(src, src)} | {(summary or {}).get(src, '-')} | {'✅' if ok else '❌ błąd - patrz log w Actions'} |")
        lines.append("")
    if coverage:
        from .coverage import markdown
        lines += markdown(coverage)
    full = [f"# Wszystkie nowe ogłoszenia {today}", ""]
    by_src: dict[str, list[dict]] = {}
    for r in recs:
        by_src.setdefault(r["source"], []).append(r)
    for src, items in by_src.items():
        full += [f"## {SOURCE_NAMES.get(src, src)} ({len(items)})", "",
                  "| Termin | Tytuł | Zamawiający | Miejscowość |", "|---|---|---|---|"]
        for r in items:
            dl = (r.get("deadline") or "")[:16].replace("T", " ")
            title = _cell(r["title"], 180)
            full.append(f"| {dl} | [{title}]({r['url']}) | {_cell(r.get('buyer'), 80)} | {_cell(r.get('city'), 40)} |")
        full.append("")
    (store.root / "digest" / "pelne").mkdir(parents=True, exist_ok=True)
    (store.root / "digest" / "pelne" / f"{today}.md").write_text("\n".join(full), encoding="utf-8")
    path = store.root / "digest" / f"{today}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)
