"""Diagnostyka: jak platformy dzielą listy na strony i jakie rodzaje list mają (bez zapisu)."""
import collections
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from bs4 import BeautifulSoup

from .http import get
from .sources import finn, logintrade as lt, marketplanet as mp
from .http import post_json
from .store import Store


def lt_one(h):
    out = {}
    for k in ("ustawowe", "przetargi", "zapytania_email", "zapytania"):
        for q in ("?status=aktualne", ""):
            try:
                html, final = get(f"https://{h}/rejestracja/{k}.html{q}", delay=1.0, timeout=60, tries=2, with_url=True)
            except RuntimeError as e:
                out[k + q] = str(e)[-22:]
                continue
            rows = lt.parse_list(html)
            pages = sorted({int(x) for x in re.findall(r"[?&](?:amp;)?page=(\d+)", html)})
            out[k + q] = [len(rows), pages[-1] if pages else 1, sum(r["active"] for r in rows), final.split("/")[-1][:40] if k not in final else "", sorted(r["id"] for r in rows if r["active"])[:40]]
    return h, out


def main(data):
    st = Store(data)
    T = sorted(st.state("logintrade")["tenants"])
    print("== logintrade")
    with ThreadPoolExecutor(4) as ex:
        for h, o in ex.map(lt_one, T[::9]):
            a = {k: v[:4] if isinstance(v, list) else v for k, v in o.items()}
            sets = {k: set(v[4]) for k, v in o.items() if isinstance(v, list)}
            base = sets.get("ustawowe?status=aktualne", set()) | sets.get("zapytania_email?status=aktualne", set())
            print(h, json.dumps(a, ensure_ascii=False), "NOWE POZA:", {k: len(v - base) for k, v in sets.items() if v - base})
    print("== marketplanet")
    kinds, big = collections.Counter(), []
    M = {h: t for h, t in st.state("marketplanet")["tenants"].items() if t.get("slug")}

    def one(x):
        h, t = x
        try:
            html = get(f"https://{h}/pn/{t['slug']}/demand/notice/public/current/list", params={"GD_pagesize": 100}, delay=0.5, tries=2)
        except RuntimeError as e:
            return h, str(e)[-60:], 0, None
        k = set(re.findall(rf"/pn/{re.escape(t['slug'])}/demand/([a-z]+/[a-z]+/[a-z]+)/list", html))
        m = re.search(r"(\d+)\s*-\s*(\d+)\s*(?:z|of|/)\s*(\d+)", BeautifulSoup(html, "lxml").get_text(" "))
        return h, k, len(mp.parse_list(html)), m and m.groups()
    with ThreadPoolExecutor(3) as ex:
        for h, k, n, m in ex.map(one, list(M.items())[::7]):
            if isinstance(k, str):
                print("  błąd", h, k)
                continue
            kinds.update(k)
            if n >= 50 or (m and int(m[2]) > n):
                big.append((h, n, m))
    print("rodzaje list", kinds.most_common(40))
    print("duże", big[:30])
    print("== finn")
    for h in sorted(set(st.state("finn").get("tenants") or {}))[:60]:
        try:
            d = post_json(f"https://{h}/graphql", {"operationName": "procurements", "query": finn.QUERY, "variables": {
                "pagination": {"page": 0, "pageSize": 50, "sort": {"type": "DEFAULT", "order": "desc"}},
                "filters": {"onlyMyProcurements": None, "completed": False, "competition": False}}}, delay=1.0)
            p = d["data"]["procurements"]
            print(" ", h, p["pageInfo"], len(p["content"]), "najstarsze", min([c.get("bipPublishDate") or "9" for c in p["content"]] or ["-"])[:10])
        except Exception as e:  # noqa: BLE001
            print(" ", h, str(e)[-80:])
    print("== sidas")
    for off in (0, 100, 200, 300):
        d = json.loads(get("https://api.sidaspzp.pl/api/v2/orders", params={"limit": 100, "offset": off, "order": "-publicationDate"}, delay=1.0))
        r = d.get("orders") or []
        print(" ", off, len(r), json.dumps(d.get("meta"))[:200], r and (r[-1].get("publicationDate"), sum((x.get("submissionDate") or "") > "2026-12-22" for x in r)))
    print("== tvp")
    for h in ("tvp.eb2b.com.pl", "zmsp.eb2b.com.pl"):
        for n in range(1, 4):
            d = json.loads(get(f"https://{h}/auction/auction/list", params={"page": n, "start": (n - 1) * 100, "limit": 100}, delay=1.0))
            for a in d["data"]:
                if (a.get("participation_requests_deadline") or a.get("current_stage_end_time") or "") > "2026-12-22" or a.get("is_open"):
                    print(" ", h, n, a["id"], a["publication_date"], a.get("participation_requests_deadline"), a.get("current_stage_end_time"), a.get("is_open"), a.get("status_name"), a["name"][:70])
            if len(d["data"]) < 100:
                break


if __name__ == "__main__":
    main(sys.argv[1])
