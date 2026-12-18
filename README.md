# radar-przetargow

Agregator ogłoszeń o zamówieniach publicznych i zapytań ofertowych (także poniżej 170 tys. zł).
Zbiera wszystko, bez filtrów. Filtry branżowe dokładamy później na zebranych danych.

Kod jest tutaj (repo publiczne, więc GitHub Actions działa bez limitu minut).
Dane trafiają do prywatnego repo `XNizi/radar-przetargow-dane`.

## Źródła

| Źródło | Co daje | Jak |
|---|---|---|
| Biuletyn Zamówień Publicznych | ogłoszenia o zamówieniu, ogłoszenia poza Pzp (`SmallContractNotice`), zmiany, wyniki | publiczne API e-Zamówień |
| TED | przetargi unijne zamawiających z Polski / z realizacją w Polsce (ogłoszenia, zmiany, wyniki) | publiczne API TED |
| Platforma e-Zamówienia | postępowania prowadzone na platformie, także bez ogłoszenia w BZP | publiczne API wyszukiwarki |
| Baza Konkurencyjności | zapytania ofertowe z projektów unijnych | publiczne API |
| platformazakupowa.pl | trwające postępowania tysięcy zamawiających | lista `/all` |
| BIP-y na *.bip.gov.pl (SSDIP) | tabela zamówień + RSS artykułów (zapytania wrzucane jako artykuły), ok. 2 tys. jednostek | parser platformy |
| Inne BIP-y i strony zamawiających | uniwersalny obserwator: sam znajduje działy „Zamówienia publiczne / Zapytania ofertowe / do 170 000 zł” i codziennie sprawdza nowe linki | heurystyka, raport w `state/bip_generic.json` |
| BIP-y na gov.pl | zamówienia i zapytania gmin, szkół, przedszkoli, OPS-ów... | parser szablonu gov.pl |

Rejestr zamawiających (adres BIP, NIP, województwo) pochodzi z oficjalnego spisu
BIP (`gov.pl/bip`). Spis jest niepełny, więc z czasem dołożymy inne listy.

Drugie, pełniejsze źródło listy zamawiających to historia BZP: każde ogłoszenie
ma nazwę, NIP/REGON, stronę internetową i adres platformy zamawiającego.
`python -m radar buyers` przechodzi ogłoszenia wstecz (do roku) i zapisuje
`registry/buyers.jsonl` oraz raport `registry/hosts.md` (które systemy są
najczęstsze, czyli dla których pisać kolejne parsery).

Rodzaj publikacji (`kind`): `nowe` (można złożyć ofertę), `zmiana`, `wynik`
(wynik, wybór oferty, unieważnienie, otwarcie ofert), `inne`.

## Jak to działa

- `Zbieranie ogłoszeń (codziennie)` - co rano zbiera nowe ogłoszenia i zapisuje
  `digest/RRRR-MM-DD.md` w repo z danymi.
- `Rejestr zamawiających (co tydzień)` - odświeża listę zamawiających i adresów BIP.
  **Uruchom go ręcznie jako pierwszy** (zakładka Actions → workflow → Run workflow),
  bo bez rejestru zbieracz BIP-ów nie ma czego sprawdzać. Pierwszy przebieg trwa kilka godzin.

Strony BIP sprawdzamy partiami: każdy przebieg ma budżet czasu i zaczyna tam,
gdzie skończył poprzedni.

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
python -m radar registry --data ../radar-przetargow-dane --minutes 10
python -m radar collect --data ../radar-przetargow-dane --only bzp,bk
python -m pytest -q tests
```

## Układ danych

```
notices/RRRR-MM.jsonl   ogłoszenia (jedno na linię), wg miesiąca pierwszego zauważenia
registry/units.jsonl    zamawiający: nazwa, BIP, NIP, województwo, powiat
state/*.json            stan zbieraczy (dokąd doszły)
digest/RRRR-MM-DD.md    dzienne zestawienie nowych ogłoszeń
```

## Dalej

- parsery kolejnych systemów BIP (madkom, finn, bip.info.pl, naszbip, ...)
- TED
- odczyt treści PDF/DOCX, filtry branżowe, ocena przez Claude
