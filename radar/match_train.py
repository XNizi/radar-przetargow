"""Uczenie modelu łączenia przetargów (radar/match_model.json). Uruchamiane ręcznie, wymaga scikit-learn:

    pip install scikit-learn && python -m radar.match_train <katalog z danymi>

Pary pewne: BZP podaje dokładny adres postępowania na platformie. Pary negatywne: najbardziej podobne inne wpisy
z tej samej platformy (na pewno inne, bo właściwy znamy). Sprawdzian: 5-krotny podział po zamawiających, więc
model jest oceniany na zamawiających, których nie widział. Nowy model zapisujemy tylko, gdy nie jest gorszy.

Uwaga po uczeniu: par bez terminu jest w danych mało, więc waga "termin_brak" potrafi się wahać, a od niej zależy
łączenie z BIP-ami. Po każdym uczeniu porównaj liczbę połączeń z BIP i obejrzyj kilkadziesiąt nowych.
Wagi z 21.12.2026 zostały przejrzane ręcznie (60 par z platform, 36 grup z terminami i BIP-ami).
"""
import json
import re
import sys
from collections import defaultdict
from datetime import date

from . import coverage, czas
from .match import FEATURES, MODEL, Matcher
from .store import Store


def main(data: str) -> int:
    import numpy as np
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import GroupKFold

    s = Store(data)
    czas.fix_old(s)
    recs = [r for _, r in s._index.values() if r["kind"] == "nowe" and r.get("title")]
    by_id = {r["id"]: r for r in recs}
    pos = []
    for r in recs:
        if r["source"] == "bzp":
            e = coverage.expected_id((r.get("ext") or {}).get("platform_url") or "", r)
            if e in by_id:
                pos.append((r["id"], e))
    # e-Zamówienia podają numer ogłoszenia w TED - druga grupa par pewnych
    ted = {}
    for r in recs:
        q = re.search(r"(\d+)-(20\d\d)", r["id"] + " " + (r.get("url") or "")) if r["source"] == "ted" else None
        if q:
            ted.setdefault(q[1].lstrip("0") + "-" + q[2], r["id"])
    for r in recs:
        q = re.search(r"(\d+)[-/](20\d\d)", str((r.get("ext") or {}).get("ted") or ""))
        if q and q[1].lstrip("0") + "-" + q[2] in ted:
            pos.append((r["id"], ted[q[1].lstrip("0") + "-" + q[2]]))
    m = Matcher(recs, model={})
    link = defaultdict(set)
    for a, b in pos:
        link[a].add(b)
        link[b].add(a)
    cand = m.candidates([r["id"] for r in recs if not r["source"].startswith("bip")])
    X, y, g = [], [], []
    for a, b in pos:
        grp = str(by_id[a].get("buyer_nip") or by_id[a].get("buyer"))
        X.append(m.features(m.docs[a], m.docs[b])), y.append(1), g.append(grp)
        for q, o in ((a, b), (b, a)):
            n = 0
            for j in cand[q]:
                dj, do = m.docs[j], m.docs[o]
                if dj.source != do.source or j in link[q] or (dj.norm == do.norm and dj.deadline == do.deadline):
                    continue
                X.append(m.features(m.docs[q], dj)), y.append(0), g.append(grp)
                n += 1
                if n >= 12:
                    break
    X, y, g = np.array(X), np.array(y), np.array(g)

    def fit(X, y):
        mu, sd = X.mean(0), X.std(0)
        sd[sd == 0] = 1
        lr = LogisticRegression(max_iter=5000).fit((X - mu) / sd, y)
        return lr.coef_[0], float(lr.intercept_[0]), mu, sd

    def prob(p, X):
        w, b, mu, sd = p
        return 1 / (1 + np.exp(-(((X - mu) / sd) @ w + b)))

    old = json.loads(MODEL.read_text(encoding="utf-8")) if MODEL.exists() else {}
    t = old.get("prog", 0.7)
    out = np.zeros(len(y))
    for tr, te in GroupKFold(5).split(X, y, g):
        out[te] = prob(fit(X[tr], y[tr]), X[te])
    rec, wrong = ((out >= t) & (y == 1)).sum() / y.sum(), int(((out >= t) & (y == 0)).sum())
    print(f"par pewnych {y.sum()}, negatywnych {(y == 0).sum()}; na parach przy progu {t}: "
          f"znalezione {rec:.1%}, błędne {wrong}")
    if rec < old.get("sprawdzian", {}).get("znalezione", 0) - 0.02:
        print("Gorzej niż obecny model - nie zapisuję.")
        return 1
    w, b, mu, sd = fit(X, y)
    r5 = lambda v: [round(float(x), 5) for x in v]
    MODEL.write_text(json.dumps({
        "cechy": FEATURES, "prog": t, "prog_ten_sam_termin": old.get("prog_ten_sam_termin", 0.4),
        "margines": old.get("margines", 0.5), "uczony": date.today().isoformat(), "par_pewnych": int(y.sum()),
        "sprawdzian": {"znalezione": round(float(rec), 4), "bledne": wrong},
        "w": r5(w), "bias": round(b, 5), "mean": r5(mu), "std": r5(sd)}, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
