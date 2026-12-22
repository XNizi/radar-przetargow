"""Uruchamianie:
    python -m radar collect --data ../dane            # codzienny zbiór
    python -m radar collect --data ../dane --only bzp,bk
    python -m radar buyers --data ../dane             # zamawiający z historii BZP
"""
import argparse
import json
import shutil
import sys
import time
from pathlib import Path
import traceback

from . import buyers, classify, coverage, czas, dedupe, digest, kompletnosc, meble, systemy
from .sources import asystent, bk, bzp, ezamowienia, eb2b, finn, josephine, logintrade, marketplanet, platformazakupowa, pzpzeto, sidas, ted
from .store import Store

ALL = ["bzp", "ted", "ezamowienia", "bk", "platformazakupowa", "ezamawiajacy", "logintrade", "josephine", "eb2b", "sidas", "finn", "pzp", "asystent"]


def log(msg):
    print(msg, flush=True)


def _platforms(store):
    """Adresy platform zamawiających z historii BZP."""
    import json
    p = store.root / "registry" / "buyers.jsonl"
    out = []
    if p.exists():
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                b = json.loads(line)
                for k in ("platform", "www"):
                    if b.get(k):
                        out.append((b[k], b))
    # plus adresy wprost z ogłoszeń BZP (rejestr trzyma jedną platformę na zamawiającego, a bywa ich więcej)
    seen = set()
    for _, r in store._index.values():
        u = (r.get("ext") or {}).get("platform_url") if r["source"] == "bzp" else None
        if u and u not in seen:
            seen.add(u)
            out.append((u, {"name": r.get("buyer"), "key": r.get("buyer_nip")}))
    # plus adresy platform zebrane wcześniej poza BZP (zamawiający, których w BZP nie ma)
    p = store.root / "registry" / "platformy.txt"
    if p.exists():
        out += [(u, {}) for u in p.read_text(encoding="utf-8").split()]
    return out


def _platform_urls(store) -> list[str]:
    """Same adresy platform podane w ogłoszeniach BZP (bez zwykłych stron www zamawiających)."""
    p = store.root / "registry" / "buyers.jsonl"
    out = [json.loads(x).get("platform") for x in p.read_text(encoding="utf-8").splitlines() if x.strip()] if p.exists() else []
    out += [(r.get("ext") or {}).get("platform_url") for _, r in store._index.values() if r["source"] == "bzp"]
    return [u for u in out if u]


def cmd_collect(args):
    store = Store(args.data)
    before = {f.name: f.read_bytes() for f in (store.root / "state").glob("*.json")}
    only = args.only.split(",") if args.only else ALL
    summary, failed = {}, []
    if {"ezamawiajacy", "eb2b", "finn", "pzp"} & set(only):
        try:
            systemy.refresh(store, _platform_urls(store), log=log)
        except Exception:  # noqa: BLE001 - bez nowych adresów zbieracze działają na już znanych
            traceback.print_exc()
    for name in only:
        t0 = time.time()
        log(f"== {name}")
        try:
            if name == "bzp":
                n = bzp.collect(store, days_back=args.days, log=log)
            elif name == "ted":
                n = ted.collect(store, days_back=args.days + 1, log=log)
            elif name == "ezamowienia":
                n = ezamowienia.collect(store, log=log)
            elif name == "bk":
                n = bk.collect(store, log=log)
            elif name == "platformazakupowa":
                n = platformazakupowa.collect(store, log=log)
            elif name == "ezamawiajacy":
                n = marketplanet.collect(store, _platforms(store), log=log, budget_min=args.mp_minutes)
            elif name == "sidas":
                n = sidas.collect(store, log=log)
            elif name == "finn":
                n = finn.collect(store, _platforms(store), log=log)
            elif name == "pzp":
                n = pzpzeto.collect(store, log=log)
            elif name == "asystent":
                n = asystent.collect(store, _platforms(store), log=log)
            elif name == "eb2b":
                n = eb2b.collect(store, _platforms(store), log=log)
            elif name == "josephine":
                n = josephine.collect(store, log=log)
            elif name == "logintrade":
                n = logintrade.collect(store, _platforms(store), log=log, budget_min=110)
            else:
                log(f"  nieznane źródło: {name}")
                continue
            summary[name] = n
        except Exception:
            failed.append(name)
            traceback.print_exc()
        store.flush()  # zapis po każdym źródle - awaria jednego nie kasuje reszty
        log(f"  {name}: nowych {summary.get(name, 0)} w {time.time() - t0:.0f}s")
    if args.export:
        # tryb równoległy: oddajemy wynik do scalenia, zestawienie zrobi krok "merge"
        out = Path(args.export)
        n = store.export(out / "records.jsonl")
        (out / "state").mkdir(parents=True, exist_ok=True)
        for f in (store.root / "state").glob("*.json"):
            if before.get(f.name) != f.read_bytes():  # tylko stany źródeł, które ten przebieg zmienił
                shutil.copy(f, out / "state" / f.name)
        (out / "summary.json").write_text(json.dumps({"summary": summary, "failed": failed}), encoding="utf-8")
        log(f"eksport: {n} ogłoszeń do {out}")
        log(f"podsumowanie: {summary}; błędy: {failed or 'brak'}")
        return 1 if failed else 0
    path = digest.write(store, summary=summary, failed=failed, coverage=_coverage(store))
    log(f"zestawienie: {path}")
    log(f"podsumowanie: {summary}; błędy: {failed or 'brak'}")
    # błąd któregokolwiek źródła = czerwony przebieg w Actions (GitHub wysyła wtedy maila)
    return 1 if failed else 0


def _coverage(store):
    try:
        cov = coverage.measure(store)
        store.save_state("coverage", cov)
        for name, p in cov["platformy"].items():
            if p["zbieramy"]:
                log(f"  pokrycie {name}: {p['mamy']}/{p['bzp']} = {p['procent']}%")
        return cov
    except Exception:  # noqa: BLE001 - pomiar nie może zepsuć zapisu danych
        traceback.print_exc()
        return None


def cmd_coverage(args):
    store = Store(args.data)
    cov = _coverage(store)
    print("\n".join(coverage.markdown(cov)))
    return 0


def cmd_merge(args):
    """Scala wyniki równoległych przebiegów (katalogi z --export) w repo danych."""
    store = Store(args.data)
    summary, failed, new = {}, [], 0
    for d in sorted(Path(x) for x in args.inputs):
        rec_f = d / "records.jsonl"
        if rec_f.exists():
            for line in rec_f.read_text(encoding="utf-8").splitlines():
                if line.strip() and store.absorb(json.loads(line)):
                    new += 1
        sd = d / "state"
        if sd.exists():
            for f in sd.glob("*.json"):
                shutil.copy(f, store.root / "state" / f.name)  # każdy przebieg ma swoje źródła
        sf = d / "summary.json"
        if sf.exists():
            s = json.loads(sf.read_text(encoding="utf-8"))
            for k, v in s["summary"].items():
                summary[k] = summary.get(k, 0) + v
            failed += [x for x in s["failed"] if x not in failed]
        else:
            failed.append(f"brak wyniku: {d.name}")
    czas.fix_old(store)
    n = classify.refix(store)
    if n:
        log(f"poprawiony rodzaj ogłoszenia: {n}")
    store.flush()
    try:
        dedupe.build(store, log=log)
    except Exception:  # noqa: BLE001 - widok przetargów nie może zepsuć zapisu danych
        traceback.print_exc()
    try:
        meble.write(store, log=log)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    cov = _coverage(store)
    try:
        kompletnosc.write(store, cov)
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    path = digest.write(store, summary=summary, failed=failed, coverage=cov)
    log(f"scalono: nowych {new}; zestawienie: {path}")
    log(f"podsumowanie: {summary}; błędy: {failed or 'brak'}")
    return 0


def cmd_buyers(args):
    store = Store(args.data)
    buyers.collect(store, log=log, budget_min=args.minutes, max_days_back=args.days_back)
    return 0


def cmd_dedupe(args):
    dedupe.build(Store(args.data), log=log)
    return 0


def cmd_cru(args):
    from . import cru
    store = Store(args.data)
    if not args.tylko_test:
        cru.collect(store, log=log)
    cru.test(store, log=log, start=args.start)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="radar")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--data", required=True)
    c.add_argument("--only")
    c.add_argument("--days", type=int, default=2)
    c.add_argument("--mp-minutes", type=float, default=45, help="budżet czasu dla ezamawiajacy")
    c.add_argument("--export", help="katalog na wynik do scalenia (przebiegi równoległe)")
    cv = sub.add_parser("coverage")
    cv.add_argument("--data", required=True)
    m = sub.add_parser("merge")
    m.add_argument("--data", required=True)
    m.add_argument("inputs", nargs="+")
    b = sub.add_parser("buyers")
    b.add_argument("--data", required=True)
    b.add_argument("--minutes", type=float, default=60)
    b.add_argument("--days-back", type=int, default=365)
    dd = sub.add_parser("dedupe")
    dd.add_argument("--data", required=True)
    cr = sub.add_parser("cru", help="rejestr umów + test pokrycia")
    cr.add_argument("--data", required=True)
    cr.add_argument("--start", help="od kiedy radar zbiera (RRRR-MM-DD)")
    cr.add_argument("--tylko-test", action="store_true")
    args = p.parse_args(argv)
    return {"collect": cmd_collect, "merge": cmd_merge, "coverage": cmd_coverage, "buyers": cmd_buyers, "dedupe": cmd_dedupe, "cru": cmd_cru}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
