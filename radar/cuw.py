"""Jednostki obsługujące szkoły: CUW, ZEAS, MZO/GZO itp. + strony organów prowadzących.

Źródła:
1. RSPO - szczegóły placówki (GET https://rspo.gov.pl/api/Institution/<id>):
   - dataTransmittingAuthority: kto składa dane za szkołę (często CUW/ZEAS),
   - e-mail szkoły w domenie jednostki obsługującej (np. pm2@cuw.bielsko-biala.pl),
   - leadAuthorities[].institution.website: strona gminy/powiatu prowadzącego szkołę.
2. Nazwy w rejestrze BIP i wśród zamawiających z BZP.
Wynik: registry/obsluga.jsonl (jednostki obsługujące + strony organów prowadzących).
"""
import json
import re
import time

import requests

from .http import UA

DETAIL = "https://rspo.gov.pl/api/Institution/{}"
NAME_RX = re.compile(
    r"centrum usług wspólnych|zesp[oó][łl] ekonomiczno|zesp[oó][łl] (obsługi|oświaty)|"
    r"(gminny|miejski|powiatowy) zesp[oó][łl] (oświaty|ekonomiczno|obsługi)|zarząd (edukacji|oświaty|jednostek oświat)|"
    r"obsług[ia] (szkół|placówek|jednostek (oświat|organizac)|oświaty)|wspólnej obsługi|centrum (oświaty|edukacji)|"
    r"biuro obsługi (szkół|oświaty)|administracji oświaty|(?-i:\b(CUW|ZEAS|ZEASiP|ZEASP|GZO|MZO|GZOS|MZOS|GZOSiP|ZOJ|MZJO|ZJO|ZOS|PZE)\b)",
    re.I,
)
# domena e-maila wspólna dla wielu szkół, wskazująca na jednostkę obsługi (cuw.x.pl, oswiata.x.pl, edukacja.x.pl...)
EMAIL_RX = re.compile(r"(?:^|[.@-])(cuw|cuwo|gcuw|mcuw|zeas\w*|gzo\w*|mzo\w*|zoj|mzjo|zjo|pze|oswiata|edukacja|edu)[.-]|\.edu\.pl$", re.I)


def _get(url, tries=3):
    for i in range(tries):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=40)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 404:
                return None
        except (requests.RequestException, ValueError):
            pass
        time.sleep(3 * (i + 1))
    return None


def _site(u):
    if not u:
        return None
    u = u.strip()
    return u if "://" in u else "https://" + u


def build(store, log=print, budget_min: float = 150):
    t0 = time.time()
    root = store.root / "registry"
    rspo = [json.loads(l) for l in (root / "rspo.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    cache_p = store.root / "state" / "rspo_details.json"
    cache = json.loads(cache_p.read_text(encoding="utf-8")) if cache_p.exists() else {}
    todo = [r for r in rspo if r.get("public") and not r.get("liquidated") and str(r["rspo"]) not in cache]
    log(f"  obsługa: szczegóły RSPO do pobrania {len(todo)}, w pamięci {len(cache)}")
    for i, r in enumerate(todo):
        if time.time() - t0 > budget_min * 60:
            log("  obsługa: koniec budżetu czasu, reszta w następnym przebiegu")
            break
        d = _get(DETAIL.format(r["rspo"]))
        if d is None:
            cache[str(r["rspo"])] = {}
            continue
        dta = d.get("dataTransmittingAuthority") or {}
        leads = [(l.get("institution") or {}) | {"name": l.get("name")} for l in d.get("leadAuthorities") or []]
        cache[str(r["rspo"])] = {
            "dta": {"name": dta.get("name"), "regon": dta.get("regon"),
                    "type": (dta.get("institutionType") or {}).get("name"),
                    "city": (dta.get("hqAddressLocality") or {}).get("name")} if dta else None,
            "email": d.get("email"), "www": d.get("website"),
            "leads": [{"name": l.get("name"), "regon": l.get("regon"), "www": l.get("website"),
                       "email": l.get("email")} for l in leads],
            "woj": ((((d.get("hqAddressLocality") or {}).get("commune") or {}).get("district") or {})
                    .get("state") or {}).get("name"),
        }
        time.sleep(0.25)
        if i % 500 == 499:
            cache_p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
            log(f"  obsługa: pobrano {i + 1}")
    cache_p.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    units: dict[str, dict] = {}

    def add(key, **kw):
        u = units.setdefault(key, {"key": key, "schools": 0, "sources": []})
        for k, v in kw.items():
            if k == "source":
                if v not in u["sources"]:
                    u["sources"].append(v)
            elif v and not u.get(k):
                u[k] = v
        return u

    dom_count = {}
    for d in cache.values():
        em = (d or {}).get("email") or ""
        if "@" in em:
            k = em.lower().split("@", 1)[1]
            dom_count[k] = dom_count.get(k, 0) + 1
    for rid, d in cache.items():
        if not d:
            continue
        woj = (d.get("woj") or "").lower() or None
        lead_regons = {l.get("regon") for l in d.get("leads") or []}
        dta = d.get("dta")
        # jednostka składająca dane, inna niż organ prowadzący = zwykle CUW/ZEAS
        if dta and dta.get("regon") and dta["regon"] not in lead_regons:
            u = add(dta["regon"], name=dta["name"], kind="obsługa szkół", city=dta.get("city"),
                    wojewodztwo=woj, source="rspo:dta")
            u["schools"] += 1
        # domena e-maila szkoły typu cuw.miasto.pl -> strona jednostki obsługującej
        em = (d.get("email") or "").lower()
        dom = em.split("@", 1)[1] if "@" in em else ""
        if dom and dom_count[dom] >= 3 and EMAIL_RX.search("@" + dom):
            u = add("dom:" + dom, name=f"jednostka obsługi ({dom})", kind="obsługa szkół",
                    www=_site(dom), wojewodztwo=woj, source="rspo:email")
            u["schools"] += 1
        # organy prowadzące (gminy, powiaty) - ich strony
        for l in d.get("leads") or []:
            if l.get("regon") and l.get("www"):
                add(l["regon"], name=l.get("name"), kind="organ prowadzący", www=_site(l["www"]),
                    wojewodztwo=woj, source="rspo:lead")

    # nazwy z rejestru BIP i zamawiających z BZP
    for fname, name_k, www_k, key_k in (("units.jsonl", "name", "bip", "nip"), ("buyers.jsonl", "name", "www", "key")):
        p = root / fname
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            b = json.loads(line)
            if b.get(name_k) and NAME_RX.search(b[name_k]):
                key = b.get(key_k) or b[name_k]
                add(key, name=b[name_k], kind="obsługa szkół", www=_site(b.get(www_k)),
                    wojewodztwo=(b.get("wojewodztwo") or b.get("province") or "").lower() or None,
                    source=f"nazwa:{fname}")

    out = root / "obsluga.jsonl"
    with out.open("w", encoding="utf-8") as fh:
        for k in sorted(units):
            fh.write(json.dumps(units[k], ensure_ascii=False, sort_keys=True) + "\n")
    obs = [u for u in units.values() if u.get("kind") == "obsługa szkół"]
    log(f"  obsługa: jednostek obsługujących {len(obs)} (z adresem www {sum(1 for u in obs if u.get('www'))}), "
        f"organów prowadzących {len(units) - len(obs)}")
    return units
