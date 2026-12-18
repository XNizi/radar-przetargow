"""Rozpoznawanie rodzaju publikacji.

kind:
  nowe     - ogłoszenie / zapytanie, na które można złożyć ofertę
  zmiana   - zmiana ogłoszenia, sprostowanie, odpowiedzi na pytania
  wynik    - wynik, wybór oferty, unieważnienie, informacja z otwarcia
  inne     - plany, ogłoszenia o wykonaniu umowy itp.
"""
import re

_WYNIK = re.compile(
    r"wynik|wybor(ze)? (najkorzystniejsz|ofert)|wyborze|unieważni|uniewazni|"
    r"informacja z otwarcia|otwarci[ae] ofert|zawiadomienie o wyborze|"
    r"udzieleni[ue] zamówienia|zawarci[ue] umowy|rozstrzygni|kwot[ay] jak[aą] zamierza",
    re.I,
)
_ZMIANA = re.compile(
    r"sprostowan|zmian[ay] (treści|ogłoszenia|terminu|swz)|zmiana ogłosz|"
    r"modyfikacj|wyjaśnieni|odpowied[zź] na pytani|odpowiedzi na pytani|przedłużeni[ea] terminu",
    re.I,
)
_INNE = re.compile(r"plan (postępowań|zamówień)|wykonani[ua] umowy|szacowani[ea] wartości", re.I)


def classify_title(title: str, hint: str | None = None) -> str:
    text = f"{hint or ''} {title or ''}"
    if _WYNIK.search(text):
        return "wynik"
    if _ZMIANA.search(text):
        return "zmiana"
    if _INNE.search(text):
        return "inne"
    return "nowe"


BZP_KIND = {
    "ContractNotice": "nowe",
    "SmallContractNotice": "nowe",
    "CompetitionNotice": "nowe",
    "NoticeUpdateNotice": "zmiana",
    "TenderResultNotice": "wynik",
    "CompetitionResultNotice": "wynik",
    "AgreementIntentionNotice": "inne",
    "ContractPerformingNotice": "inne",
    "AgreementUpdateNotice": "inne",
    "TenderPlanNotice": "inne",
    "ConcessionNotice": "nowe",
    "NoticeUpdateConcession": "zmiana",
    "ConcessionIntentionAgreementNotice": "inne",
    "ConcessionAgreementNotice": "wynik",
    "ConcessionUpdateAgreementNotice": "inne",
    "CircumstancesFulfillmentNotice": "inne",
}
