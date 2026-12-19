"""Dzienne zestawienie nowych ogłoszeń (Markdown w repo z danymi)."""
from datetime import date, datetime

SOURCE_NAMES = {
    "bzp": "Biuletyn Zamówień Publicznych",
    "ted": "TED (przetargi unijne)",
    "ezamowienia": "Platforma e-Zamówienia",
    "bk": "Baza Konkurencyjności",
    "platformazakupowa": "platformazakupowa.pl",
    "logintrade": "Logintrade", "josephine": "ProEbiz (Josephine)", "eb2b": "eB2B", "sidas": "SIDAS PZP", "finn": "FINN e-ZP", "ezamawiajacy": "ezamawiajacy.pl (Marketplanet)",
    "bip-govpl": "BIP-y na gov.pl",
    "bip-ssdip": "BIP-y na *.bip.gov.pl",
    "bip-www": "Inne BIP-y i strony zamawiających",
}


def _cell(text, n: int) -> str:
    """Tekst do komórki tabeli: bez enterów i pionowych kresek."""
    t = " ".join(str(text or "").split()).replace("|", "/")
    return t[:n] + ("…" if len(t) > n else "")


def _open(rec: dict, today: str) -> bool:
    dl = (rec.get("deadline") or "")[:10]
    return not dl or dl >= today


def write(store, filters=None, summary=None, failed=None, coverage=None) -> str:
    today = date.today().isoformat()
    recs = [r for r in store.new_records() if r["kind"] == "nowe" and _open(r, today)
            and not (r.get("ext") or {}).get("baseline")]
    # to samo postępowanie z BZP i z listy platformy e-Zamówienia pokazujemy raz
    bzp_tenders = {(r.get("ext") or {}).get("tenderId") for r in recs if r["source"] == "bzp"}
    recs = [r for r in recs if not (r["source"] == "ezamowienia"
                                    and r["id"].split(":", 1)[1] in bzp_tenders)]
    if filters:
        recs = [r for r in recs if filters(r)]
    recs.sort(key=lambda r: (r["source"], r.get("deadline") or "9999"))
    lines = [f"# Nowe ogłoszenia {today}", "",
             f"Razem: **{len(recs)}** (wszystkie nowe publikacje z dziś; wyniki, unieważnienia i zmiany pominięte).", ""]
    if summary is not None or failed:
        lines += ["## Stan źródeł", "", "| Źródło | Nowych rekordów | Stan |", "|---|---|---|"]
        for src in list(summary or {}) + [f for f in (failed or []) if f not in (summary or {})]:
            ok = src not in (failed or [])
            lines.append(f"| {SOURCE_NAMES.get(src, src)} | {(summary or {}).get(src, '-')} | {'✅' if ok else '❌ błąd - patrz log w Actions'} |")
        lines.append("")
    if coverage:
        from .coverage import markdown
        lines += markdown(coverage)
    by_src: dict[str, list[dict]] = {}
    for r in recs:
        by_src.setdefault(r["source"], []).append(r)
    for src, items in by_src.items():
        lines += [f"## {SOURCE_NAMES.get(src, src)} ({len(items)})", "",
                  "| Termin | Tytuł | Zamawiający | Miejscowość |", "|---|---|---|---|"]
        for r in items:
            dl = (r.get("deadline") or "")[:16].replace("T", " ")
            title = _cell(r["title"], 180)
            lines.append(f"| {dl} | [{title}]({r['url']}) | {_cell(r.get('buyer'), 80)} | {_cell(r.get('city'), 40)} |")
        lines.append("")
    path = store.root / "digest" / f"{today}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return str(path)
