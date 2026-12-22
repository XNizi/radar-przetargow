"""Diagnostyka: czy listy, których nie czytamy (public, during), mają otwarte pozycje spoza czytanych."""
import collections
import random
import sys
from datetime import date

from .http import get
from .sources import marketplanet as mp
from .store import Store


def main(data):
    st = Store(data)
    T = {h: t for h, t in st.state("marketplanet")["tenants"].items() if t.get("slug")}
    random.seed(4)
    pick = ["ztp.ezamawiajacy.pl", "otwock-szpital.ezamawiajacy.pl", "urazowka.ezamawiajacy.pl", "pcm.ezamawiajacy.pl"] + random.sample(sorted(T), 60)
    extra, today = collections.Counter(), date.today().isoformat()
    for h in pick:
        s = T[h]["slug"]
        got = {}
        for k in ("publicpzp/current", "lowcost/current", "research/current", "public/current", "publicpzp/during", "lowcost/during", "public/during"):
            try:
                rows = mp.parse_list(get(f"https://{h}/pn/{s}/demand/notice/{k}/list", params={"GD_pagesize": 100, "GD_sortCol": 5, "GD_sortOrder": "desc"}, delay=0.6, tries=2))
            except RuntimeError as e:
                got[k] = str(e)[-20:]
                continue
            got[k] = {r["id"]: (r.get("name", "")[:60], r.get("publicationDate"), r.get("stageEndDate")) for r in rows}
        base = set().union(*[set(got[k]) for k in ("publicpzp/current", "lowcost/current", "research/current") if isinstance(got[k], dict)])
        for k in ("public/current", "publicpzp/during", "lowcost/during", "public/during"):
            if isinstance(got[k], dict):
                new = {i: v for i, v in got[k].items() if i not in base and (mp._dt(v[2]) or "9")[:10] >= today}
                extra[k] += len(new)
                if new:
                    print(h, T[h].get("lists"), k, len(got[k]), "spoza:", len(new), list(new.values())[:3])
        if h in pick[:4]:
            print("  ", h, {k: (len(v) if isinstance(v, dict) else v) for k, v in got.items()}, [v for d in got.values() if isinstance(d, dict) for v in d.values()][:12])
    print("RAZEM spoza:", dict(extra))


if __name__ == "__main__":
    main(sys.argv[1])
