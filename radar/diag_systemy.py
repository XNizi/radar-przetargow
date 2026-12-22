"""Kontrola niezależna od zbieraczy: na świeżo czyta listy losowych zamawiających i sprawdza, czy każda otwarta
pozycja jest w bazie. Pozycje opublikowane po ostatnim zbieraniu liczy osobno (to nie braki)."""
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from .sources import asystent, bk, eb2b, ezamowienia, finn, josephine, logintrade, marketplanet, platformazakupowa, pzpzeto, sidas, ted
from .store import Store


class Probe(Store):
    """Pusty magazyn ze stanem prawdziwego: zbieracz pisze tutaj, a my porównujemy z bazą."""

    def __init__(self, real: Store, tmp, state: dict):
        super().__init__(tmp)
        self._st = state
        self.real = real

    def state(self, name):
        return self._st.setdefault(name, {})

    def save_state(self, name, data):
        self._st[name] = data


def main(data: str, n: int = 60):
    import tempfile
    real = Store(data)
    today = date.today().isoformat()
    random.seed()
    quiet = lambda *_: None

    def tenants(name, key="tenants"):
        t = real.state(name).get(key) or {}
        pick = random.sample(sorted(t), min(n, len(t)))
        return {name: {**real.state(name), key: {k: dict(t[k]) for k in pick} if isinstance(t, dict) else pick, "cursor": 0}}
    pzp_hosts = {k: v for k, v in real.state("systemy").items() if v.get("system") == "pzp"}
    J = {
        "logintrade": (tenants("logintrade"), lambda s: logintrade.collect(s, [], log=quiet, budget_min=25)),
        "ezamawiajacy": (tenants("marketplanet"), lambda s: marketplanet.collect(s, [], log=quiet, budget_min=25)),
        "eb2b": (tenants("eb2b", "hosts"), lambda s: eb2b.collect(s, [], log=quiet, budget_min=25)),
        "finn": (tenants("finn"), lambda s: finn.collect(s, [], log=quiet, budget_min=25)),
        "asystent": ({"asystent": real.state("asystent")}, lambda s: asystent.collect(s, [], log=quiet)),
        "pzp": ({"systemy": pzp_hosts}, lambda s: pzpzeto.collect(s, log=quiet)),
        "josephine": ({}, lambda s: josephine.collect(s, log=quiet)),
        "sidas": ({}, lambda s: sidas.collect(s, log=quiet)),
        "bk": ({}, lambda s: bk.collect(s, log=quiet)),
        "ezamowienia": ({}, lambda s: ezamowienia.collect(s, log=quiet)),
        "platformazakupowa": ({}, lambda s: platformazakupowa.collect(s, log=quiet)),
        "ted": ({}, lambda s: ted.collect_open(s, log=quiet)),
    }

    def one(item):
        name, (state, fn) = item
        with tempfile.TemporaryDirectory() as d:
            s = Probe(real, d, state)
            try:
                fn(s)
            except Exception as e:  # noqa: BLE001
                return name, None, str(e)[:150], [], {}
            rep = s._st.get(f"lista_{name}") or {}
            op = [r for _, r in s._index.values() if (r.get("deadline") or "")[:10] >= today]
            miss = [r for r in op if not real.has(r["id"])]
            last = ((real.state(f"lista_{name}") or {}).get("kiedy") or "9")[:16]
            late = [r for r in miss if (r.get("published") or "")[:16] >= last]
            stale = [r for r in op if real.has(r["id"]) and (real.get(r["id"]).get("deadline") or "")[:10] != r["deadline"][:10]]
            return name, (len(op), len(miss), len(late), len(stale)), None, [r for r in miss if r not in late][:8], rep
    with ThreadPoolExecutor(12) as ex:
        for name, c, err, miss, rep in ex.map(one, J.items()):
            if err:
                print(f"KONTROLA {name}: BŁĄD {err}")
                continue
            op, m, late, stale = c
            print(f"KONTROLA {name}: otwartych {op}, w bazie {op - m} ({100 * (op - m) / max(1, op):.1f}%), nowsze niż zbieranie {late}, "
                  f"inny termin {stale}, bez odpowiedzi {len(rep.get('bez_odpowiedzi') or [])}, do końca {rep.get('do_konca')}, wg platformy {rep.get('na_platformie')}")
            for r in miss:
                print("     brak:", r["id"], r.get("published"), r.get("deadline"), (r.get("title") or "")[:70], r.get("url"))
            if rep.get("bez_odpowiedzi"):
                print("     bez odpowiedzi:", rep["bez_odpowiedzi"][:12])


if __name__ == "__main__":
    main(sys.argv[1])
