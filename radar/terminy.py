"""Termin składania ofert odczytany z treści ogłoszenia na stronie urzędu (albo z załączonego PDF/DOCX).

Bierzemy datę tylko wtedy, gdy stoi tuż przy słowach o składaniu ofert. Brak pewności = brak terminu:
zły termin jest gorszy niż pusty.
"""
import io
import re
import zipfile
from datetime import date, timedelta
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .http import get, get_bytes

_M = {"stycz": 1, "lut": 2, "mar": 3, "kwie": 4, "maj": 5, "czerw": 6, "lip": 7, "sierp": 8, "wrze": 9,
      "październik": 10, "pazdziernik": 10, "listopad": 11, "grud": 12}
_DATE = (r"(?:(?P<d>\d{1,2})\s?[.\-/]\s?(?P<m>\d{1,2})\s?[.\-/]\s?(?P<y>20\d\d)|(?P<y2>20\d\d)[.\-/](?P<m2>\d{1,2})[.\-/](?P<d2>\d{1,2})|"
         r"(?P<d3>\d{1,2})\.?\s+(?P<mon>stycz\w*|lut\w*|mar[zc]\w*|kwie\w*|maja?|czerw\w*|lip\w*|sierp\w*|wrze\w*|pa[źz]dziernik\w*|listopad\w*|grud\w*)\s+(?P<y3>20\d\d))")
_HOUR = r"(?:[^0-9]{0,40}?(?:godz\w*\.?|do|o|,|\s)\s*(?P<h>[01]?\d|2[0-3])\s?[:.\-]?\s?(?P<min>[0-5]\d)\b)?"
_LEAD = (r"(?:termin\w*\s+(?:na\s+)?(?:sk[łl]adani\w*|z[łl]o[żz]eni\w*|nadsy[łl]ani\w*|przyjmowani\w*|up[łl]ywu sk[łl]adania)|"
         r"ofert[ęy]?\w*[^.;:]{0,60}?(?:sk[łl]ada[ćc]|z[łl]o[żz]y[ćc]|przes[łl]a[ćc]|dostarczy[ćc]|przesy[łl]a[ćc]|nades[łl]a[ćc])|"
         r"(?:sk[łl]ada[ćc]|z[łl]o[żz]y[ćc]|przes[łl]a[ćc]|dostarczy[ćc])[^.;:]{0,60}?ofert\w*|"
         r"sk[łl]adani\w*\s+(?:i otwarci\w*\s+)?ofert\w*|sk[łl]adania wniosk\w*|"
         r"oferty (?:nale[żz]y |mo[żz]na )?(?:sk[łl]ada|przyjmuj)\w*|data z[łl]o[żz]enia ofert)")
_RX = re.compile(_LEAD + r"(?P<gap>.{0,260}?)" + _DATE + _HOUR, re.I | re.S)
_BAD = re.compile(r"otwarci|realizac|wykonani|zwi[ąa]zani|obowi[ąa]zywani|publikac|zamieszcz|og[łl]oszeni[ae] z dnia|"
                  r"Dz\.? ?U|ustaw|pyta[ńn]|wyja[śs]nie|rozpocz[ęe]ci|roz?strzygni|podpisani", re.I)
_DOC = re.compile(r"\.(pdf|docx)($|\?)", re.I)
_DOC_GOOD = re.compile(r"zaprosz|zapytan|og[łl]osz|\bswz\b|siwz|zam[óo]wien|rozeznan", re.I)


def _mk(m) -> date | None:
    g = m.groupdict()
    try:
        if g["d"]:
            return date(int(g["y"]), int(g["m"]), int(g["d"]))
        if g["y2"]:
            return date(int(g["y2"]), int(g["m2"]), int(g["d2"]))
        mon = g["mon"].lower().replace("ź", "z")
        return date(int(g["y3"]), next(v for k, v in _M.items() if mon.startswith(k.replace("ź", "z"))), int(g["d3"]))
    except (ValueError, StopIteration):
        return None


def find_deadline(text: str, published: str | None = None, today: date | None = None) -> str | None:
    text = re.sub(r"\s+", " ", text)
    base = date.fromisoformat(published[:10]) if published else (today or date.today()) - timedelta(days=60)
    hits = []
    pos = 0
    while m := _RX.search(text, pos):
        pos = m.start() + 8
        gap = m.group("gap")
        d = _mk(m)
        if not d or _BAD.search(gap) or not base <= d <= base + timedelta(days=200):
            continue
        h = f"{int(m.group('h')):02d}:{m.group('min')}:00" if m.group("h") else None
        hits.append((len(gap), d, h))
    if not hits:
        return None
    # ten sam dzień powtórzony kilka razy albo najbliżej słów "termin składania ofert"
    days = [d for _, d, _ in hits]
    best = max(set(days), key=lambda x: (days.count(x), -min(g for g, d, _ in hits if d == x)))
    hour = next((h for _, d, h in hits if d == best and h), None)
    return f"{best.isoformat()}T{hour}" if hour else best.isoformat()


def _doc_text(data: bytes) -> str:
    if data[:4] == b"%PDF":
        from pypdf import PdfReader
        r = PdfReader(io.BytesIO(data))
        return " ".join((p.extract_text() or "") for p in r.pages[:12])
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = z.read("word/document.xml").decode("utf-8", "replace")
        return re.sub(r"<[^>]+>", " ", re.sub(r"</w:p>", " \n", xml)).replace("&nbsp;", " ") if xml else ""
    return ""


def _doc_deadline(url: str, published: str | None) -> str | None:
    try:
        return find_deadline(_doc_text(get_bytes(url, delay=1.0)), published)
    except Exception:  # noqa: BLE001 - uszkodzony plik nie może niczego zatrzymać
        return None


def from_page(url: str, published: str | None = None, max_docs: int = 2) -> tuple[str | None, str]:
    """(termin, skąd). Skąd: strona, plik, brak."""
    if _DOC.search(url):
        d = _doc_deadline(url, published)
        return d, "plik" if d else "brak"
    html, final = get(url, delay=1.0, tries=1, timeout=30, with_url=True)
    soup = BeautifulSoup(html, "lxml")
    docs = []
    for a in soup.find_all("a", href=True):
        u, t = urljoin(final, a["href"].strip()), " ".join(a.get_text(" ").split()) + " " + (a.get("title") or "")
        if _DOC.search(urlparse(u).path) or re.search(r"\.(pdf|docx)\b", t, re.I):
            docs.append((0 if _DOC_GOOD.search(t + " " + urlparse(u).path) else 1, len(docs), u))
    for tag in soup.select("script, style, noscript, nav, footer"):
        tag.decompose()
    d = find_deadline(soup.get_text(" "), published)
    if d:
        return d, "strona"
    for good, _, u in sorted(docs)[:max_docs]:
        if good == 0 or len(docs) <= 2:
            d = _doc_deadline(u, published)
            if d:
                return d, "plik"
    return None, "brak"
