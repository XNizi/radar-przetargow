# radar-przetargow

Zbiera ogłoszenia o zamówieniach publicznych i zapytania ofertowe z BZP, TED, Bazy Konkurencyjności i platform
zakupowych. Ten sam przetarg z kilku źródeł łączy w jeden wpis.

Kod jest tutaj (repo publiczne, więc GitHub Actions działa bez limitu minut).
Dane trafiają do prywatnego repo `XNizi/radar-przetargow-dane`.

## Źródła

| Źródło | Skąd |
|---|---|
| Biuletyn Zamówień Publicznych, e-Zamówienia | publiczne API |
| TED (przetargi unijne w Polsce) | publiczne API |
| Baza Konkurencyjności | publiczne API |
| platformazakupowa.pl | lista trwających postępowań (na co dzień początek, w niedzielę całość) |
| ezamawiajacy.pl (Marketplanet), Logintrade, eB2B, FINN, SIDAS, Josephine | publiczne listy |
| PZP (ZETO), Asystent Postępowania | publiczne listy |

Część urzędów ma te same programy pod własnymi adresami (np. zamowienia.um.warszawa.pl).
`radar/systemy.py` rozpoznaje je po adresach podanych w BZP.

## Jak to działa

- `Zbieranie ogłoszeń (codziennie)`: zbiera, łączy duble (`radar/dedupe.py`, model w `radar/match.py`)
  i zapisuje wynik w repo z danymi.
- `Lista zamawiających z BZP`: strony i platformy zamawiających z ogłoszeń BZP (`registry/buyers.jsonl`).
- `Rejestr umów + test pokrycia`: umowy z Centralnego Rejestru Umów i test, ile z nich radar miał wcześniej na liście.

Rodzaj publikacji (`kind`): `nowe` (można złożyć ofertę), `zmiana`, `wynik`, `inne`.

## Konfiguracja (jednorazowo)

1. Utwórz token: GitHub → Settings → Developer settings → Personal access tokens →
   **Fine-grained tokens** → Generate new token.
   - Repository access: *Only select repositories* → `radar-przetargow-dane`
   - Permissions → Repository permissions → **Contents: Read and write**
2. W tym repo: Settings → Secrets and variables → Actions → New repository secret,
   nazwa `DATA_REPO_TOKEN`, wartość: token z punktu 1.

## Lokalnie

```
pip install -r requirements.txt
python -m radar collect --data ../radar-przetargow-dane --only bzp,bk
python -m pytest -q tests
```

## Układ danych

```
notices/RRRR/MM/DD.jsonl.gz   ogłoszenia, wg dnia pierwszego zauważenia
views/przetargi.jsonl.gz      przetargi po połączeniu dubli
MEBLE.md                      codzienna lista mebli i wyposażenia
registry/                     zamawiający, platformy, rejestr umów
state/                        dokąd doszły zbieracze
digest/                       dzienne zestawienia
```
