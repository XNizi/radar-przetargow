"""Narzędzie diagnostyczne: pobiera adresy i wypisuje status, typ i początek treści.
Uruchamiane z Actions (workflow "Sprawdź adresy"), bo tam jest pełny internet."""
import json
import sys

import requests

from .http import UA


def main(urls: list[str], chars: int = 1500):
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8", "Accept-Language": "pl-PL,pl;q=0.9"})
    for u in urls:
        u = u.strip()
        if not u:
            continue
        print("=" * 100)
        print("URL:", u)
        try:
            if u.startswith("POST "):
                _, url, body = u.split(" ", 2)
                r = s.post(url, json=json.loads(body), timeout=40)
            else:
                r = s.get(u, timeout=40)
            print("STATUS:", r.status_code, "| FINAL:", r.url, "| TYPE:", r.headers.get("content-type"),
                  "| LEN:", len(r.content))
            print(r.text[:chars])
        except Exception as e:  # noqa: BLE001
            print("BŁĄD:", e)


if __name__ == "__main__":
    main(sys.argv[1:])
