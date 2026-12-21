"""Podsumowanie próby zbieraczy na własnych domenach: co rozpoznano i ile ogłoszeń dał każdy adres."""
import collections
import json
import sys
from pathlib import Path


def main(out: str):
    d = Path(out)
    st = json.loads((d / "state" / "systemy.json").read_text(encoding="utf-8"))
    print("programy:", dict(collections.Counter(e.get("system") or ("błąd" if e.get("error") else "zwykła strona") for e in st.values())))
    n, ex = collections.Counter(), {}
    for line in (d / "records.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        k = ":".join(r["id"].split(":")[:2]) if r["source"] != "asystent" else "asyst"
        n[k] += 1
        ex.setdefault(k, r)
    print("ogłoszenia wg źródła:", dict(collections.Counter({s: sum(v for k, v in n.items() if k.split(":")[0] == s) for s in {k.split(":")[0] for k in n}})))
    own = {e["host"]: e["system"] for e in st.values() if e.get("system")}
    for h, s in sorted(own.items(), key=lambda x: (x[1], x[0])):
        k = next((k for k in n if k.endswith(":" + h)), None)
        r = ex.get(k) or {}
        print(f"{s:12} {h:40} {n.get(k, 0):4}  {r.get('published')} -> {r.get('deadline')} | {r.get('buyer')} | {(r.get('title') or '')[:60]}")
    for f in ("pzp", "finn", "eb2b", "asystent", "marketplanet"):
        p = d / "state" / f"{f}.json"
        if p.exists():
            s = json.loads(p.read_text(encoding="utf-8"))
            t = s.get("tenants") or s.get("orgs") or {}
            err = {**(s.get("errors") or {}), **{h: e["error"] for h, e in t.items() if e.get("error")}}
            if f in ("finn", "marketplanet"):
                err = {h: e for h, e in err.items() if h in own}
            print(f"błędy {f}: {len(err)}")
            for h, e in list(err.items())[:25]:
                print("   ", h, e[-130:])


if __name__ == "__main__":
    main(sys.argv[1])
