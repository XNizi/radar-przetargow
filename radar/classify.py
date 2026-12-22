"""Rozpoznawanie rodzaju publikacji.

kind:
  nowe     - ogłoszenie / zapytanie, na które można złożyć ofertę
  zmiana   - zmiana ogłoszenia, sprostowanie, odpowiedzi na pytania
  wynik    - wynik, wybór oferty, unieważnienie, informacja z otwarcia
  inne     - plany, ogłoszenia o wykonaniu umowy itp.
"""
import re

# Na platformach tytuł to nazwa zamówienia, więc samo słowo "wynik" czy "udzielenie zamówienia" niczego nie znaczy
# ("Postępowanie o udzielenie zamówienia na ubezpieczenie gminy", "Wdrożenie wyników prac B+R").
# Za wynik/zmianę uznajemy tylko tytuł, który od tego się zaczyna.
_SIG = r"^[\W\d]*(?:[\w.\-/]*\d[\w.\-/]*\s+)*\W*"  # numer sprawy na początku
_WYNIK = re.compile(
    _SIG + r"(?:(?:informacja|zawiadomienie|ogłoszenie|protokół|komunikat)\s+(?:o |z |dot\w*\.? )*)?"
    r"(?:wynik\w*\s+(?:postępowania|przetargu|zapytania|konkursu)|wyb[oó]r\w*\s+(?:najkorzystniejsz\w*\s+)?oferty(?!\s+(?:zakup|na\b|dostaw))|"
    r"unieważni|uniewazni|otwarci[aeu]\s+ofert|rozstrzygni|udzieleni[ue]\s+zamówienia|kwo\w+\s+jak[aą])|"
    r"\bunieważnion[oey]\b", re.I)
_ZMIANA = re.compile(_SIG + r"(?:sprostowan|zmian[ay] (?:treści|ogłoszenia|terminu|swz)|wyjaśnieni\w+ (?:treści|do|swz)|"
                     r"odpowied\w+ na pytani|przedłużeni[ea] terminu)", re.I)
_INNE = re.compile(_SIG + r"(?:plan\s+(?:\d{4}\s+)?(?:plan\s+)?(?:postępowań|zamówień)|ogłoszenie o wykonaniu umowy)", re.I)


def classify_title(title: str) -> str:
    text = " ".join((title or "").split())
    if _INNE.search(text):
        return "inne"
    if _WYNIK.search(text):
        return "wynik"
    if _ZMIANA.search(text):
        return "zmiana"
    return "nowe"


def refix(store) -> int:
    """Rodzaj zapisanych wpisów z platform wg aktualnych reguł (BZP i TED podają rodzaj same)."""
    n = 0
    for day, r in store._index.values():
        if r["source"] not in ("bzp", "ted"):
            k = classify_title(r.get("title") or "")
            if k != r.get("kind"):
                r["kind"] = k
                store._dirty.add(day)
                n += 1
        if r["source"] == "eb2b":
            from .sources.eb2b import _DONE
            ext = r.get("ext") or {}
            done = bool(_DONE.search(ext.get("status") or ""))
            if done != bool(ext.get("zakonczone")):
                r["ext"] = {**ext, "zakonczone": done}
                store._dirty.add(day)
                n += 1
    return n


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
