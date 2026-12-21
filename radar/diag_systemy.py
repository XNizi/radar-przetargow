"""Diagnostyka: jaki program stoi pod adresem zamawiającego (własna domena)? Jedna strona na adres."""
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

from .http import get

SIG = [("marketplanet", r"/pn/[\w-]+/demand|Marketplanet|servlet/HomeServlet|mp\.siteUtils"),
       ("finn", r"/procurements|e-zp\.finn|FINN"), ("eb2b", r"eb2b|open-preview-auction"),
       ("logintrade", r"logintrade|zapytania_email"), ("smartpzp", r"smartpzp"), ("sidas", r"sidas|madkom"),
       ("asystent", r"asystent\.postepowania"), ("zeto", r"zeto"), ("propublico", r"propublico"),
       ("pzakupowa", r"platformazakupowa\.pl")]


def one(line):
    host, urls = line
    for u in urls + [f"https://{host}/"]:
        try:
            html, final = get(u.split("#")[0], delay=1.0, tries=1, timeout=25, with_url=True)
        except RuntimeError as e:
            err = str(e)[-60:]
            try:
                if "SSL" not in err:
                    continue
                html, final = get(u.split("#")[0], delay=1.0, tries=1, timeout=25, with_url=True, verify=False)
            except RuntimeError as e2:
                err = str(e2)[-60:]
                continue
        t = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        js = [urlparse(urljoin(final, x)).path[-40:] for x in re.findall(r'<script[^>]+src="([^"]+)"', html)][:3]
        gen = re.search(r'name="generator" content="([^"]+)', html, re.I)
        sig = [n for n, rx in SIG if re.search(rx, html + final, re.I)]
        return f"{host} | {','.join(sig) or '-'} | {len(html)} | {' '.join((t[1] if t else '').split())[:60]} | {final[:70]} | {' '.join(js)} | {gen[1][:30] if gen else ''}"
    return f"{host} | BLAD {err}"


def main(path):
    jobs = []
    for line in open(path, encoding="utf-8"):
        p = [x.strip() for x in line.rstrip("\n").split("|")]
        jobs.append((p[0].split(" ", 1)[1], p[2].split()[:1]))
    with ThreadPoolExecutor(20) as ex:
        for r in ex.map(one, jobs):
            print("SYS", r)


if __name__ == "__main__":
    main(sys.argv[1])
