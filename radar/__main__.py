"""Uruchamianie:
    python -m radar collect --data ../dane            # codzienny zbiór
    python -m radar collect --data ../dane --only bzp,bk
    python -m radar registry --data ../dane           # rejestr ze spisu BIP
    python -m radar buyers --data ../dane             # zamawiający z historii BZP
"""
import argparse
import sys
import time
import traceback

from . import buyers, cuw, digest, registry, rspo
from .sources import bk, bzp, ezamowienia, generic, marketplanet, platformazakupowa, samorzad, ssdip, ted
from .units import all_units
from .store import Store

ALL = ["bzp", "ted", "ezamowienia", "bk", "platformazakupowa", "ezamawiajacy", "bip-govpl", "bip-ssdip", "bip-www"]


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
    return out


def cmd_collect(args):
    store = Store(args.data)
    only = args.only.split(",") if args.only else ALL
    summary, failed = {}, []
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
            elif name == "bip-govpl":
                n = samorzad.collect(store, all_units(store, args.region), log=log, budget_min=args.bip_minutes)
            elif name == "ezamawiajacy":
                n = marketplanet.collect(store, _platforms(store), log=log, budget_min=45)
            elif name == "bip-www":
                n = generic.collect(store, all_units(store, args.region), log=log, budget_min=args.www_minutes)
            elif name == "bip-ssdip":
                n = ssdip.collect(store, all_units(store, args.region), log=log, budget_min=args.bip_minutes)
            else:
                log(f"  nieznane źródło: {name}")
                continue
            summary[name] = n
        except Exception:
            failed.append(name)
            traceback.print_exc()
        store.flush()  # zapis po każdym źródle - awaria jednego nie kasuje reszty
        log(f"  {name}: nowych {summary.get(name, 0)} w {time.time() - t0:.0f}s")
    path = digest.write(store, summary=summary, failed=failed)
    log(f"zestawienie: {path}")
    log(f"podsumowanie: {summary}; błędy: {failed or 'brak'}")
    # błąd któregokolwiek źródła = czerwony przebieg w Actions (GitHub wysyła wtedy maila)
    return 1 if failed else 0


def cmd_registry(args):
    store = Store(args.data)
    registry.build(store, log=log, budget_min=args.minutes)
    return 0


def cmd_buyers(args):
    store = Store(args.data)
    buyers.collect(store, log=log, budget_min=args.minutes, max_days_back=args.days_back)
    return 0


def cmd_rspo(args):
    store = Store(args.data)
    n = rspo.collect(store, state_ids=[int(x) for x in args.states.split(",")], log=log)
    log(f"RSPO: razem {n} placówek")
    return 0


def cmd_obsluga(args):
    store = Store(args.data)
    cuw.build(store, log=log, budget_min=args.minutes)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="radar")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--data", required=True)
    c.add_argument("--only")
    c.add_argument("--days", type=int, default=2)
    c.add_argument("--bip-minutes", type=float, default=60)
    c.add_argument("--region", help="tylko jednostki z województwa, np. śląskie")
    c.add_argument("--www-minutes", type=float, default=150)
    r = sub.add_parser("registry")
    r.add_argument("--data", required=True)
    r.add_argument("--minutes", type=float, default=300)
    b = sub.add_parser("buyers")
    b.add_argument("--data", required=True)
    b.add_argument("--minutes", type=float, default=60)
    b.add_argument("--days-back", type=int, default=365)
    rs = sub.add_parser("rspo")
    rs.add_argument("--data", required=True)
    rs.add_argument("--states", default="12", help="id województw RSPO, 12 = śląskie")
    ob = sub.add_parser("obsluga")
    ob.add_argument("--data", required=True)
    ob.add_argument("--minutes", type=float, default=150)
    args = p.parse_args(argv)
    return {"collect": cmd_collect, "registry": cmd_registry, "buyers": cmd_buyers, "rspo": cmd_rspo, "obsluga": cmd_obsluga}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
