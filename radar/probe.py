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
                try:
                    r = s.get(u, timeout=40)
                except requests.exceptions.SSLError as e:
                    # niepełny łańcuch certyfikatów na stronie: publiczny odczyt, niczego nie wysyłamy
                    print("ZŁY CERTYFIKAT, czytam bez sprawdzania:", str(e)[-120:])
                    r = s.get(u, timeout=40, verify=False)
            print("STATUS:", r.status_code, "| FINAL:", r.url, "| TYPE:", r.headers.get("content-type"),
                  "| LEN:", len(r.content))
            import os, re as _re
            pat = os.environ.get("GREP")
            if pat:
                # zamiast początku strony: fragmenty wokół trafień wzorca (max 8)
                for m in list(_re.finditer(pat, r.text, _re.I))[:8]:
                    print("...", r.text[max(0, m.start() - chars // 2): m.end() + chars // 2].replace("\n", " "), "...")
                print("TRAFIEŃ:", len(_re.findall(pat, r.text, _re.I)))
            else:
                print(r.text[:chars])
        except Exception as e:  # noqa: BLE001
            print("BŁĄD:", e)


if __name__ == "__main__":
    main(sys.argv[1:])
