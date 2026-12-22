import json
import tempfile
from pathlib import Path

from radar import digest
from radar.classify import classify_title
from radar.registry import parse_card
from radar.sources import platformazakupowa, samorzad
from radar.store import Store

FX = Path(__file__).parent / "fixtures"


def test_platformazakupowa_list():
    items = platformazakupowa.parse_list((FX / "pz_list.html").read_text())
    assert len(items) == 2
    a = items[0]
    assert a["tid"] == "1425587"
    assert a["title"].startswith("Wykonanie dokumentacji projektowej")
    assert "(ID" not in a["title"]
    assert a["buyer"] == "Gmina Wielka Nieszawka"
    assert a["deadline"] == "2026-12-18T20:28:00"
    assert items[1]["buyer"] == "Urząd Miejski w Świętochłowicach"


def test_gov_detail():
    d = samorzad.parse_detail((FX / "gov_detail.html").read_text())
    assert d["title"].startswith("Świadczenie usług pocztowych")
    assert d["status zamówienia"] == "Aktualne"
    assert d["rodzaj ogłoszenia"] == "Ogłoszenie o zamówieniu"
    assert d["data zakończenia"] == "20.11.2026 10:00"
    assert d["published"] == "2026-11-12T12:49:00"


def test_gov_list():
    base = "https://samorzad.gov.pl/web/zs-kostomloty-drugie"
    items = samorzad.parse_list((FX / "gov_list.html").read_text(), base)
    assert len(items) == 4
    assert items[3] == (base + "/Zapytanie-ofertowe-nr-zsk42026", "Zapytanie ofertowe nr ZSK.4.2026")
    kinds = [classify_title(t) for _, t in items]
    assert kinds == ["wynik", "nowe", "wynik", "nowe"]


def test_bip_card():
    c = parse_card((FX / "bip_card.html").read_text())
    assert c["bip"] == "http://www.bip.barcin.pl"
    assert c["nip"] == "5621772523"
    assert c["wojewodztwo"] == "Kujawsko-pomorskie"
    assert c["powiat"] == "żniński"


def test_govpl_detect():
    assert samorzad.is_govpl("https://samorzad.gov.pl/web/gmina-jaslo")
    assert samorzad.is_govpl("https://www.gov.pl/web/nadlesnictwo-rokita")
    assert not samorzad.is_govpl("http://kalety.bip.gov.pl")
    assert samorzad.unit_base("https://samorzad.gov.pl/web/gmina-jaslo/zamowienia") == "https://samorzad.gov.pl/web/gmina-jaslo"


def test_classify():
    assert classify_title("Unieważnienie postępowania na dostawę mebli") == "wynik"
    assert classify_title("Informacja z otwarcia ofert") == "wynik"
    assert classify_title("Sprostowanie ogłoszenia") == "zmiana"
    assert classify_title("Zapytanie ofertowe na dostawę sof do przedszkola") == "nowe"


def test_store_and_digest():
    with tempfile.TemporaryDirectory() as d:
        s = Store(d)
        rec = {"id": "pz:1", "source": "platformazakupowa", "kind": "nowe", "title": "Meble",
               "url": "https://x/1", "deadline": "2999-01-01T10:00:00"}
        assert s.upsert(rec) is True
        assert s.upsert(rec) is False
        s.upsert({**rec, "id": "pz:2", "kind": "wynik"})
        s.flush()
        import gzip
        files = list((Path(d) / "notices").glob("*/*/*.jsonl.gz"))
        assert len(files) == 1 and len(gzip.open(files[0], "rt").read().splitlines()) == 2
        s2 = Store(d)
        assert s2.has("pz:1") and not s2.new_ids
        p = digest.write(s)
        txt = Path(p).read_text()
        assert "branż: **1**" in txt and "MEBLE.md" in txt
        assert "Meble" in (Path(d) / "digest" / "pelne" / Path(p).name).read_text()


def test_digest_cell():
    assert digest._cell("ZAPYTANIE\nNR 10 | test", 100) == "ZAPYTANIE NR 10 / test"


def test_bzp_buyer_body():
    from radar.buyers import host_of, parse_body, system_of
    a = parse_body((FX / "bzp_small.txt").read_text())
    assert a["www"] == "https://www.katowice-airport.com/pl/biznes/przetargi"
    assert a["kind"].startswith("Zamawiający sektorowy")
    b = parse_body((FX / "bzp_cn.txt").read_text())
    assert b["www"] == "https://www.polsl.pl"
    assert b["platform"] == "https://polsl.ezamawiajacy.pl/app/login"
    assert b["activity"] == "Edukacja"
    assert system_of(host_of(b["platform"])) == "ezamawiajacy.pl (Marketplanet)"
    assert system_of(host_of("https://samorzad.gov.pl/web/gmina-jaslo")) == "BIP gov.pl"


def test_ted_record():
    from radar.sources.ted import _record
    r = _record({"publication-number": "874993-2026", "form-type": "competition",
                 "notice-title": {"pol": "Polska – Meble – Dostawa mebli do przedszkola", "eng": "x"},
                 "buyer-name": {"pol": ["Gmina X"]},
                 "deadline-receipt-tender-date-lot": ["2026-12-30+01:00"],
                 "place-of-performance": ["PL213", "POL"], "classification-cpv": ["39160000", "39160000"]})
    assert r["kind"] == "nowe" and r["title"] == "Dostawa mebli do przedszkola"
    assert r["buyer"] == "Gmina X" and r["deadline"] == "2026-12-30" and r["province"] == "PL21"
    assert r["cpv"] == "39160000"


def test_ssdip():
    from radar.sources import ssdip
    rows = ssdip.parse_table((FX / "ssdip_list.html").read_text())
    assert [r["pid"] for r in rows] == ["67737", "67313"]
    assert rows[0]["deadline"] is None and rows[0]["mode"] == "zamówienie z wolnej ręki"
    assert ssdip._iso_deadline(rows[1]["deadline"]) == "2026-12-29T10:00:00"
    d = ssdip.parse_detail((FX / "ssdip_detail.html").read_text())
    assert d["rodzaj ogłoszenia"] == "Ogłoszenie o zamówieniu" and d["miasto"] == "Kalety"
    items = ssdip.parse_rss((FX / "ssdip_rss.xml").read_text())
    proc = [i["title"] for i in items if ssdip.is_procurement_article(i["title"], i["desc"])]
    assert proc == ["Zapytanie ofertowe na dostawę pufów do świetlicy"]
    assert items[1]["published"] == "2026-12-18T09:00:00"
    assert ssdip.is_ssdip("http://kalety.bip.gov.pl") and not ssdip.is_ssdip("https://samorzad.gov.pl/web/x")


def test_all_units_merge():
    import json, tempfile
    from radar.units import all_units
    with tempfile.TemporaryDirectory() as d:
        s = Store(d)
        s.save_registry({1: {"id": 1, "name": "Miasto Kalety", "bip": "http://kalety.bip.gov.pl", "nip": "1"}})
        (Path(d) / "registry" / "buyers.jsonl").write_text(
            json.dumps({"key": "1", "name": "Miasto Kalety", "www": "kalety.bip.gov.pl"}) + "\n" +
            json.dumps({"key": "2", "name": "Gmina Y", "www": "https://y.bip.gov.pl"}) + "\n")
        u = all_units(s)
        assert [x["name"] for x in u] == ["Miasto Kalety", "Gmina Y"]


def test_generic_items():
    from radar.sources import generic
    page = "https://bip.orzesze.pl/bip/zamowienia-do-170-000-zl"
    items = generic.extract_items((FX / "www_section.html").read_text(), page, set())
    assert [i["title"] for i in items] == [
        "ZGKiM Orzesze - Zakup energii elektrycznej na potrzeby zasilania obiektów",
        "Zapytanie ofertowe na dostawę pufów do przedszkola"]
    assert items[0]["published"] == "2026-09-30" and items[1]["published"] == "2026-12-18"
    assert generic.SECTION.search("Zamówienia do 170 000 zł")
    assert generic.SECTION.search("Zapytania ofertowe")
    assert generic.NOT_SECTION.search("Przetargi nieruchomości")
    assert generic.OWN_SOURCES.search("samorzad.gov.pl") and not generic.OWN_SOURCES.search("bip.orzesze.pl")


def test_store_legacy_migration():
    import json, tempfile
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "notices").mkdir()
        (Path(d) / "notices" / "2026-12.jsonl").write_text(
            json.dumps({"id": "pz:9", "first_seen": "2026-12-18T10:00:00+00:00", "title": "x"}) + "\n")
        s = Store(d)
        assert s.has("pz:9")
        s.flush()
        assert not (Path(d) / "notices" / "2026-12.jsonl").exists()
        assert (Path(d) / "notices" / "2026" / "12" / "18.jsonl.gz").exists()
        assert Store(d).has("pz:9")


def test_find_bip_link():
    from bs4 import BeautifulSoup
    from radar.sources.generic import find_bip_link
    html = ('<a href="/o-nas">O szkole</a><a href="https://sp1-bobrowniki.biposwiata.pl/">'
            '<img alt="Biuletyn Informacji Publicznej" src="bip.png"></a>')
    assert find_bip_link(BeautifulSoup(html, "lxml"), "https://sp1.bobrowniki.pl/") == "https://sp1-bobrowniki.biposwiata.pl/"


def test_norm_region():
    from radar.units import norm_region
    assert norm_region("PL24") == norm_region("Śląskie") == norm_region("ŚLĄSKIE") == "śląskie"


def test_naive_timestamps():
    from radar.registry import _ts
    from datetime import datetime, timezone
    assert (datetime.now(timezone.utc) - _ts("2026-12-18T10:00:00")).days >= 0


def test_marketplanet():
    from radar.sources import marketplanet as mp
    html = (FX / "mp_list.html").read_text()
    rows = mp.parse_list(html)
    assert rows[0]["id"] == "244564" and rows[0]["organization"] == "Miasto Łódź"
    assert mp._dt(rows[0]["offerDeadline"]) == "2026-12-21T10:00:00"
    assert mp.menu_lists(html, "ML") == ["public", "lowcost"]
    assert mp.tenant("https://uml.ezamawiajacy.pl/pn/ML/demand/345572/notice/public/details") == ("uml.ezamawiajacy.pl", "ML")
    assert mp.tenant("https://amw.ezamawiajacy.pl") == ("amw.ezamawiajacy.pl", None)


def test_cuw_patterns():
    from radar.cuw import EMAIL_RX, NAME_RX
    assert EMAIL_RX.search("@cuw.bielsko-biala.pl") and not EMAIL_RX.search("@gmail.com")
    for n in ["Centrum Usług Wspólnych w Tychach", "Zespół Ekonomiczno-Administracyjny Szkół i Przedszkoli w Chrzanowie",
              "Gminny Zespół Oświaty w Bobrownikach", "ZEAS Ożarowice", "Miejski Zarząd Oświaty"]:
        assert NAME_RX.search(n), n
    assert not NAME_RX.search("Gmina Kalety")
    assert not NAME_RX.search("Zespół Szkół Technicznych w Trzcianie")
    assert not NAME_RX.search("Samodzielny Publiczny Zakład Opieki Zdrowotnej Zespół Opieki Zdrowotnej")
    for dom in ["edukacja.czestochowa.pl", "pze-pszczyna.pl", "gzosip.jasienica.pl", "edu.strumien.pl", "sosnowiec.edu.pl"]:
        assert EMAIL_RX.search("@" + dom), dom
    assert not EMAIL_RX.search("@orzesze.pl")


def test_export_merge(tmp_path):
    import json
    from radar.__main__ import main
    from radar.store import Store
    a, b, d = tmp_path / "a", tmp_path / "b", tmp_path / "dane"
    for root, rid in ((a, "x1"), (b, "x2")):
        st = Store(root)
        st.upsert({"id": rid, "source": "bip-www", "kind": "nowe", "title": "Zakup mebli " + rid})
        st.save_state("bip_generic_0z2" if rid == "x1" else "bzp", {"last_run": "t"})
        st.export(root / "out" / "records.jsonl")
        (root / "out" / "state").mkdir()
        for f in (root / "state").glob("*.json"):
            (root / "out" / "state" / f.name).write_bytes(f.read_bytes())
        (root / "out" / "summary.json").write_text(json.dumps({"summary": {"bip-www": 1}, "failed": []}))
    Store(d)
    assert main(["merge", "--data", str(d), str(a / "out"), str(b / "out")]) == 0
    st = Store(d)
    assert st.has("x1") and st.has("x2")
    assert (d / "state" / "bip_generic_0z2.json").exists() and (d / "state" / "bzp.json").exists()


def test_shard_split():
    import zlib
    hosts = [f"sp{i}.example.pl" for i in range(200)]
    parts = [[h for h in hosts if zlib.crc32(h.encode()) % 6 == i] for i in range(6)]
    assert sum(map(len, parts)) == 200 and all(parts)


def test_generic_sections_and_urls():
    from radar.sources.generic import SECTION, NOT_SECTION, SECTION_HREF, BAD_BIP_LINK, clean_url
    ok = ["Przetargi i ogłoszenia", "Ogłoszenia o przetargach", "Zapytania cenowe",
          "Postępowania poniżej 130 tys.", "Informacje o zamówieniach", "Zamówienia publiczne - ogłoszenia i wyniki"]
    for t in ok:
        assert SECTION.search(t) and not NOT_SECTION.search(t), t
    for t in ["Przetargi na sprzedaż nieruchomości", "Dzierżawa gruntów - przetarg", "Plan zamówień publicznych"]:
        assert NOT_SECTION.search(t), t
    assert SECTION_HREF.search("/zamowienia-publiczne?") and not SECTION_HREF.search("/aktualnosci?")
    assert BAD_BIP_LINK.search("https://www.gov.pl/web/bip") and not BAD_BIP_LINK.search("https://bip.x.pl/")
    assert clean_url("http:// https://gopsjelesnia.naszops.pl/bip") == "https://gopsjelesnia.naszops.pl/bip"
    assert clean_url("https://p12.eduportal. bielsko.pl") == "https://p12.eduportal.bielsko.pl"
    assert clean_url("bip.gmina.pl") == "https://bip.gmina.pl"


def test_http_short_error():
    from radar.http import _permanent, _short_error
    e = Exception("HTTPSConnectionPool(host='x', port=443): Max retries exceeded (Caused by NameResolutionError(...))")
    assert _permanent(e) and _short_error(e).startswith("DNS")


def test_bzp_platform_and_coverage_ids():
    from radar.sources.bzp import _platform
    from radar.coverage import expected_id, same_buyer, same_title
    body = "<h3>2.6.) Adres strony internetowej prowadzonego postępowania</h3><p><a href='x'>https://platformazakupowa.pl/transakcja/1405507</a></p>"
    assert _platform({"noticeType": "ContractNotice", "htmlBody": body}) == "https://platformazakupowa.pl/transakcja/1405507"
    txt = open(FX / "bzp_cn.txt", encoding="utf-8").read()
    assert _platform({"noticeType": "ContractNotice", "htmlBody": txt}) == "https://polsl.ezamawiajacy.pl/app/login"
    assert _platform({"noticeType": "TenderResultNotice", "htmlBody": body}) is None
    assert expected_id("https://platformazakupowa.pl/transakcja/1405507", {}) == "pz:1405507"
    assert expected_id("https://zus.ezamawiajacy.pl/pn/zus/demand/337699/notice/public/details", {}) is None
    assert expected_id("https://ezamowienia.gov.pl/mp-client/search/list/ocds-148610-54a31c5f-387f-48fd-87e6-a6c2d4d3f322", {}).startswith("ezp:ocds-148610-54a31c5f")
    assert expected_id("https://polsl.ezamawiajacy.pl/app/login", {}) is None
    assert same_buyer("Gmina Miasto Tychy", "GMINA MIASTO TYCHY - Urząd Miasta")
    assert same_title("ZP.271.5.2026 Dostawa mebli do Szkoły Podstawowej nr 3 w Tychach",
                      "Dostawa mebli do Szkoły Podstawowej nr 3 w Tychach")
    assert not same_title("Dostawa mebli do szkoły", "Remont dachu budynku urzędu gminy")


def test_logintrade_list():
    from radar.sources.logintrade import parse_list, tenant
    rows = parse_list((FX / "lt_list.html").read_text(encoding="utf-8"))
    assert len(rows) == 1
    r = rows[0]
    assert r["id"] == "248590" and r["znak"] == "RIZPiFZ.271.79.2026" and r["buyer"] == "Gmina Celestynów"
    assert r["created"] == "2026-12-17T15:33:00" and r["deadline"] == "2027-01-05T11:00:00" and r["active"]
    assert tenant("https://celestynow.logintrade.net/rejestracja/ustawowe.html") == "celestynow.logintrade.net"
    assert tenant("https://www.logintrade.pl") is None
    from radar.coverage import expected_id
    assert expected_id(r["url"], {}) == "lt:celestynow.logintrade.net:248590"


def test_josephine_list():
    from radar.sources import josephine
    html = (FX / "josephine_list.html").read_text(encoding="utf-8")
    rows = josephine.parse_list(html)
    assert len(rows) == 2
    r = rows[0]
    assert r["id"] == "85369" and r["znak"] == "SA.270.47.2026" and r["bzp"] == "2026/BZP 00607259/01"
    assert r["title"].startswith("Budowa kancelarii") and r["cpv"] == "45000000-7"
    assert r["buyer"] == "PGL LP Nadleśnictwo Strzelce Opolskie" and r["country"] == "PL"
    assert r["prog"] == "Próg zamówień od 170 000 ZŁ" and r["status"] == "Trwająca"
    assert r["deadline"] == "2027-01-04T09:00:00"
    assert r["url"] == "https://josephine.proebiz.com/pl/tender/85369/summary"
    assert rows[1]["country"] == "CZ"
    assert josephine._next_pages(html, josephine.LIST_URL)[0].endswith("page=2")
    with tempfile.TemporaryDirectory() as d:
        store = Store(Path(d))
        orig = josephine.get
        josephine.get = lambda url, **kw: html
        try:
            assert josephine.collect(store, log=lambda *a: None) == 1
        finally:
            josephine.get = orig
        assert store.state("josephine")["pages"] == 2


def test_clean_item_title():
    from radar.sources.generic import clean_item_title as c
    assert c("czytaj dalej na temat: ZAPYTANIE OFERTOWE na dowóz dzieci") == "ZAPYTANIE OFERTOWE na dowóz dzieci"
    assert c("Zapytanie ofertowe komputery Perspektywa 3P cz2 Przejdź dalej") == "Zapytanie ofertowe komputery Perspektywa 3P cz2"
    for bad in ["Zamówienia publiczne", "Przetargi", "Kwiecień 2021", "Plan zamówień publicznych na rok 2022",
                "Załącznik nr 6 - Projektowane postanowienia umowy.docx", "Przejdź do mapy serwisu", "Klauzula informacyjna", ""]:
        assert c(bad) is None, bad
    assert c("Dostawa mebli do Przedszkola nr 5") == "Dostawa mebli do Przedszkola nr 5"


def test_eb2b_record():
    from radar.sources.eb2b import record, tenant
    a = {"id": 542782, "name": "SVA/4620 Termomodernizacja bud. nr 2 \n", "auction_number": "SVA/4620-829/2026",
         "company_name": "AMW SINEVIA SP. Z O.O.", "region_name": "MAZOWIECKIE", "publication_date": "2026-12-18 19:40:00",
         "participation_requests_deadline": "2027-01-07 09:00:00", "slug": "sva-4620", "status_name": "Etap składania ofert",
         "is_open": True}
    r = record("platforma.eb2b.com.pl", a)
    assert r["id"] == "eb2b:platforma.eb2b.com.pl:542782" and r["province"] == "mazowieckie"
    assert r["deadline"] == "2027-01-07T09:00:00" and r["url"].endswith("/open-preview-auction.html/542782/sva-4620")
    assert tenant("https://ilot.eb2b.com.pl/open-preview-auction.html/3133/x") == "ilot.eb2b.com.pl"
    from radar.coverage import expected_id
    assert expected_id("https://ilot.eb2b.com.pl/open-preview-auction.html/3133/x", {}) == "eb2b:ilot.eb2b.com.pl:3133"


def test_sidas_finn_records():
    from radar.sources.sidas import record as srec
    from radar.sources.finn import record as frec, tenant
    o = {"id": "ab0837ea-e514-4128-8f17-e0006a554f5a", "orderedObject": "„Świadczenie usługi przewozu”.",
         "purchaser": {"name": "Gmina Słomniki", "city": "Słomniki"}, "publicationDate": "2026-12-18T04:05:00+01:00",
         "submissionDate": "2027-01-21T09:30:00+01:00", "referenceNumber": "RIiR.271.38.2026", "mainCpvCode": "60112000-6"}
    r = srec(o)
    assert r["id"] == "sidas:ab0837ea-e514-4128-8f17-e0006a554f5a" and r["deadline"] == "2027-01-21T09:30:00"
    assert r["buyer"] == "Gmina Słomniki" and r["url"].endswith("/zamowienia/ab0837ea-e514-4128-8f17-e0006a554f5a")
    p = {"id": "360", "internalId": "IOW.271.12.2026", "bipPublishDate": "2026-12-02T11:59:21.946Z",
         "bzpId": "2026/BZP 00572184", "submittingOffersDeadline": "2026-12-11T10:00:00.000Z",
         "name": "Sukcesywna dostawa artykułów żywnościowych", "type": "DOST", "mode": "PBN"}
    f = frec("gwwreczycawielka.e-zp.finn.pl", p, "Gmina Wręczyca Wielka")
    assert f["deadline"] == "2026-12-11T11:00:00" and f["ext"]["rodzaj"] == "Dostawy"
    assert tenant("https://gwwreczycawielka.e-zp.finn.pl/procurements/353/procurement") == "gwwreczycawielka.e-zp.finn.pl"
    from radar.coverage import expected_id
    assert expected_id("https://gwwreczycawielka.e-zp.finn.pl/procurements/353/procurement", {}) == "finn:gwwreczycawielka.e-zp.finn.pl:353"


def test_server_group():
    from radar.http import server_group as g
    assert g("ugtelatyn.bip.lubelskie.pl") == g("zdpradzynpodlaski.bip.lubelskie.pl") == "lubelskie.pl"
    assert g("bip.ugklodzko.nv.pl") == "nv.pl"
    assert g("bip.gaworzyce.com.pl") == "gaworzyce.com.pl"
    assert g("www.zsp1.edupage.org") == "edupage.org"
    assert g("ug.malechowo.ibip.pl") == "ibip.pl"


def test_dedupe(tmp_path, monkeypatch):
    from radar import dedupe as _d
    monkeypatch.setattr(_d, "BIP_ON", True)
    from datetime import date
    from radar.store import Store
    from radar import dedupe
    st = Store(tmp_path)
    st.upsert({"id": "bzp:1", "source": "bzp", "kind": "nowe", "title": "Dostawa mebli do SP 3 w Tychach",
               "buyer": "Gmina Miasto Tychy", "deadline": "2099-01-10T10:00:00",
               "ext": {"bzpNumber": "2026/BZP 00608185", "platform_url": "https://platformazakupowa.pl/transakcja/1405507"}})
    st.upsert({"id": "pz:1405507", "source": "platformazakupowa", "kind": "nowe",
               "title": "ZP.271.5.2026 Dostawa mebli do SP 3 w Tychach", "buyer": "Gmina Miasto Tychy",
               "deadline": "2099-01-10T10:00:00"})
    st.upsert({"id": "finn:x:1", "source": "finn", "kind": "nowe", "title": "Inny tytuł zupełnie",
               "ext": {"bzp": "2026/BZP 00608185/01 z dnia 2026-11-25"}})
    st.upsert({"id": "w1", "source": "bip-www", "kind": "nowe", "title": "Zapytanie ofertowe na dostawę papieru",
               "url": "https://bip.a.pl/1"})
    st.upsert({"id": "w2", "source": "bip-www", "kind": "nowe", "title": "Zapytanie ofertowe na dostawę papieru",
               "url": "https://bip.b.pl/1"})
    st.upsert({"id": "w3", "source": "bip-www", "kind": "nowe", "title": "Przetarg ustny na sprzedaż działki nr 5",
               "url": "https://bip.b.pl/2"})
    stats = dedupe.build(st, today=date(2026, 12, 19))
    assert stats["ogloszen"] == 5 and stats["przetargow"] == 3


def test_platform_links():
    from radar.sources import generic
    generic._tl.plats = set()
    generic._note('<a href="https://radzymin.ezamawiajacy.pl/pn/radzymin/demand">x</a> '
                  '<a href="https://platformazakupowa.pl/pn/ug_nowytarg">y</a> <a href="https://google.com">z</a>')
    assert generic._tl.plats == {"https://radzymin.ezamawiajacy.pl/pn/radzymin/demand",
                                 "https://platformazakupowa.pl/pn/ug_nowytarg"}


def test_marketplanet_link_i_termin():
    from radar.sources import marketplanet as mp
    assert mp.notice_url("x.ezamawiajacy.pl", "x", 5) == "https://x.ezamawiajacy.pl/pn/x/demand/notice/public/5/details"
    html = ('<table><tr><th data-mpgrid-id="name"></th><th data-mpgrid-id="stageEndDate"></th></tr>'
            '<tr class="dataRow" id="5"><td>Meble</td><td>2026-12-23 10:00</td></tr></table>')
    assert mp._dt(mp.parse_list(html)[0]["stageEndDate"]) == "2026-12-23T10:00:00"


def test_wojewodztwa():
    from radar.dedupe import province_name as p
    assert p({"source": "bzp", "province": "PL22"}) == "pomorskie"
    assert p({"source": "ted", "province": "PL22"}) == "śląskie"
    assert p({"source": "ted", "province": "PLZZ"}) is None
    assert p({"source": "bip-www", "province": "Śląskie"}) == "śląskie"


def test_meble_grupy():
    from radar.meble import group
    g = lambda t, c=None: group({"title": t, "cpv": c})
    for t in ("Dostawa mebli biurowych", "Zakup puf do żłobka", "Dostawa ławek i krzeseł", "Wymiana tapicerki siedzisk",
              "Sukcesywna dostawa krzeseł, kanap oraz foteli"):
        assert g(t) == "meble", t
    assert g("Dostawa stolików", "39130000-2 (Meble biurowe)") == "meble"
    assert g("Dostawa mebli laboratoryjnych") == "wyposazenie"
    assert g("Dostawa wyposażenia do Klubu Seniora") == "wyposazenie"
    for t in ("Termomodernizacja szkoły w Skrzeszewie", "GAŁKA MEBLOWA INOX", "Zszywki tapicerskie", "Dostawa kanapek",
              "Odbiór odpadów i wyposażenie PSZOK", "Dostawa wyposażenia serwerowni", "Dostawa szafy chłodniczej"):
        assert g(t) is None, t


def test_termin_z_tytulu_i_strona_jednostki():
    from radar.dedupe import _site, title_deadline
    assert title_deadline("Zapytanie. Termin składania ofert: 01.12.2026 r. godz. 24:00") == "2026-12-01"
    assert title_deadline("Dostawa 01.12.2026") is None
    assert _site({"url": "https://www.gov.pl/web/psse-otwock/abc"}) == "www.gov.pl/psse-otwock"
    assert _site({"url": "https://bip.kotla.pl/Document/1"}) == "bip.kotla.pl"


def test_meble_powtorki_i_po_terminie():
    from radar.meble import pick
    def t(title, dl, src, buyer="Politechnika Warszawska"):
        return {"title": title, "deadline": dl, "buyer": buyer, "aktualny": True, "cpv": None, "province": None,
                "zrodla": [{"source": src, "id": f"{src}:{title}", "url": "u"}]}
    rows = [t("Dostawa mebli do pomieszczeń Wydziału Mechatroniki", "2026-12-28T09:00:00", "ted"),
            t("WM.261.51.2026 Dostawa mebli do pomieszczeń Wydziału Mechatroniki", "2026-12-28T09:00:00", "platformazakupowa"),
            t("AG 25/26 Dostawa mebli IV", "2026-12-28T11:00:00", "bzp"),
            t("AG 26/26 Dostawa mebli V", "2026-12-28T12:00:00", "bzp"),
            t("Zakup krzeseł", "2026-12-21T09:00:00", "bzp")]
    got = [x["title"] for x in pick(rows, now="2026-12-21T21:00")["meble"]]
    assert len(got) == 3 and "Zakup krzeseł" not in got


def test_odczyt_bez_linkow():
    from radar.sources.generic import extract_items
    u = "https://bip.x.pl/zamowienia"
    # sam tekst
    t = extract_items("<main><h1>Zamówienia</h1><h3>Dostawa artykułów żywnościowych na rok 2027</h3>"
                      "<p>Załącznik nr 1 - formularz ofertowy do postępowania</p></main>", u, set())
    assert [i["title"] for i in t] == ["Dostawa artykułów żywnościowych na rok 2027"] and "#t" in t[0]["url"]
    # plik PDF jako ogłoszenie, załącznik pominięty
    f = extract_items('<a href="/a/zo.pdf">Zapytanie ofertowe na dowóz posiłków (299 kB, PDF)</a>'
                      '<a href="/a/zal.docx">Załącznik nr 2 - wzór umowy na dostawę</a>', u, set())
    assert [i["title"] for i in f] == ["Zapytanie ofertowe na dowóz posiłków"]
    # przycisk "czytaj dalej" bierze tytuł z nagłówka wpisu, także z <header> w środku artykułu
    m = extract_items('<article><header><h2>Remont dachu budynku szkoły w Wiśle</h2></header>'
                      '<a href="/remont-dachu">Czytaj dalej</a></article>', u, set())
    assert m[0]["title"].startswith("Remont dachu") and m[0]["url"] == "https://bip.x.pl/remont-dachu"
    # blok z całą treścią, który ma "menu" w nazwie klasy, nie może zniknąć
    b = extract_items('<div class="menu-content"><h1>Przetargi</h1><a href="/?id=5">Budowa kanalizacji w Wierzchlesie, etap IV</a></div>', u, set())
    assert len(b) == 1


def test_lista_stron():
    from radar.sources.generic import OWN_SOURCES, _backoff, canon
    from radar.sources.samorzad import is_govpl, unit_base
    for h in ("bip.katowice.kmp.policja.gov.pl", "bip.lasy.gov.pl", "www.busko.sr.gov.pl", "katowice.praca.gov.pl"):
        assert not OWN_SOURCES.search(h), h
    for h in ("www.gov.pl", "samorzad.gov.pl", "ezamowienia.gov.pl", "x.ezamawiajacy.pl", "platformazakupowa.pl"):
        assert OWN_SOURCES.search(h), h
    assert canon("https://www.x.pl/index.php") == canon("http://x.pl/") == "x.pl"
    assert canon("https://bip.malopolska.pl/szkola-a") != canon("https://bip.malopolska.pl/szkola-b")
    assert is_govpl("http://www.gov.pl/us-szczecinek") and unit_base("http://www.gov.pl/us-szczecinek").endswith("/web/us-szczecinek")
    assert not is_govpl("https://www.gov.pl/") and not is_govpl("https://bip.lasy.gov.pl/x")
    assert [_backoff(n) for n in (1, 4, 8, 20)] == [1, 3, 7, 30]


def test_kodowanie():
    from types import SimpleNamespace as N
    from radar.http import _encoding
    body = '<meta charset="iso-8859-2"><p>złożenia'.encode("iso-8859-2")
    r = N(headers={"Content-Type": "text/html"}, encoding="ISO-8859-1", content=body, apparent_encoding="x")
    assert body.decode(_encoding(r)).endswith("złożenia")
    r = N(headers={"Content-Type": "text/html"}, encoding="ISO-8859-1", content="złoże".encode(), apparent_encoding="x")
    assert _encoding(r) == "utf-8"


def test_tytul_z_rokiem():
    from radar.sources.generic import clean_item_title as c
    assert c("Dostawa mebli na rok 2027") and c("Sukcesywna dostawa żywności na rok 2027")
    assert not c("Zamówienia publiczne rok 2024") and not c("Przetargi - rok 2023")


def test_ten_sam_przetarg_inaczej_zapisany():
    from radar.coverage import same_tender as s
    a = {"title": "Dostawa pomocy dydaktycznych i wyposażenia do szkół", "buyer": "GMINA KRZYMÓW", "deadline": "2026-12-28T09:00:00"}
    b = {"title": "RI.271.58.2026 Dostawa pomocy dydaktycznych i wyposażenia", "buyer": "Urząd Gminy Krzymów", "deadline": "2026-12-28T10:00:00"}
    assert s(a, b)
    assert not s(a, {**b, "deadline": "2027-01-08T10:00:00"})
    assert not s(a, {**b, "deadline": None, "buyer": "Gmina Rajcza"})


def test_czas_polski_i_przedluzony_termin():
    from radar.czas import utc_to_pl
    from radar.dedupe import latest_deadline as d
    assert utc_to_pl("2026-12-28T09:00:00Z") == "2026-12-28T10:00:00"
    assert utc_to_pl("2026-07-01T08:00:00") == "2026-07-01T10:00:00"  # latem dwie godziny
    assert utc_to_pl("2026-12-28") == "2026-12-28" and utc_to_pl(None) is None
    assert d([{"deadline": "2027-01-08T08:30:00"}, {"deadline": "2027-01-28T08:30:00"}]) == "2027-01-28T08:30:00"
    assert d([{"deadline": "2027-01-08"}, {"deadline": "2027-01-08T10:00:00"}]) == "2027-01-08T10:00:00"
    # ponad 30 dni różnicy: ufamy ogłoszeniu urzędowemu
    assert d([{"source": "bzp", "deadline": "2026-12-30T10:00:00"},
              {"source": "eb2b", "deadline": "2027-02-24T12:00:00"}]) == "2026-12-30T10:00:00"


def test_model_laczenia():
    from radar.match import Matcher
    def r(i, src, title, buyer, dl):
        return {"id": i, "source": src, "title": title, "buyer": buyer, "deadline": dl, "ext": {}}
    rec = [
        r("a", "bzp", "Zbieranie i utylizacja padłej zwierzyny z dróg - Rejon Dróg w Złotowie", "Wielkopolski Zarząd Dróg", "2026-12-21T10:00:00"),
        r("b", "platformazakupowa", "WZDW.271.64.2026 Zbieranie i utylizacja padłej zwierzyny z dróg - Rejon Dróg w Złotowie", "Wielkopolski Zarząd Dróg", "2026-12-21T10:00:00"),
        r("c", "platformazakupowa", "WZDW.271.158.2026 Zbieranie i utylizacja padłej zwierzyny z dróg - Rejon Dróg w Kole", "Wielkopolski Zarząd Dróg", "2026-12-21T10:00:00"),
        r("d", "bzp", "Słoneczna energia w budynkach użyteczności publicznej G7 (OZE w SP4)", "Miasto Kostrzyn nad Odrą", "2027-01-08T08:30:00"),
        r("e", "platformazakupowa", "ZP.271.37.2026.AP Słoneczna energia w budynkach użyteczności publicznej G7 (OZE w SP4)", "Urząd Miasta Kostrzyn nad Odrą", "2027-01-28T08:30:00"),
        r("f", "ezamowienia", "Budowa kanalizacji sanitarnej w miejscowości Tanowo i Witorza - etap II", "Zakład Wodociągów Police", "2027-01-29T10:00:00"),
        r("g", "bk", "Nadzór inwestorski nad zadaniem Budowa kanalizacji sanitarnej w miejscowości Tanowo i Witorza - etap II", "Zakład Wodociągów Police", "2027-01-29T10:00:00"),
    ] + [r(f"x{i}", "ted", f"Dostawa odczynników numer {i} dla laboratorium szpitala {i}", f"Szpital {i}", "2027-02-01") for i in range(40)]
    m = Matcher(rec)
    got = {frozenset(p[1:]) for p in m.links([x["id"] for x in rec], 0.7, 0.5)[0]}
    assert frozenset("ab") in got and frozenset("de") in got
    assert frozenset("ac") not in got and frozenset("fg") not in got


def test_systemy_rozpoznanie():
    from radar.systemy import KNOWN, host_of, recognise
    assert recognise("<title>FINN E-ZAMÓWIENIA PUBLICZNE</title>", "") == "finn"
    assert recognise("<title>Platforma Marketplanet</title>", "") == "marketplanet"
    assert recognise("<title>Urząd</title> ogłoszenia na eB2B, FINN i Marketplanet " + "x" * 900, "") is None
    assert host_of("zamowienia.olsztyn.eu/#/x") == "zamowienia.olsztyn.eu" and host_of("bip@gmina.pl") is None
    assert KNOWN.search("gmina.e-zp.finn.pl") and not KNOWN.search("e-zp.pawlowice.pl")


def test_pzp_i_asystent_rekordy(tmp_path):
    from radar.coverage import expected_id
    from radar.sources import asystent, finn, pzpzeto
    from radar.store import Store
    uid = "99dedc5e-20a8-44b8-bb18-0383913341cd"
    r = pzpzeto.record("pzp.dubiecko.pl", {
        "uuid": uid, "name": "Sukcesywna dostawa artykułów spożywczych", "number": "PZP.271.20.2026",
        "publicationDate": "2026-12-15T12:38:58.377", "offersDate": "2026-12-28T12:00:00",
        "unitName": "Miasto i Gmina Dubiecko", "cpvCodes": [{"code": "03142500-3", "description": "Jaja"}]})
    assert r["deadline"] == "2026-12-28T12:00:00" and r["published"] == "2026-12-15T12:38:58"
    assert r["cpv"] == "03142500-3 (Jaja)" and expected_id(r["url"], {}) == r["id"]
    o = {"id": 2377, "name": "Usługi opiekuńcze", "published_at": "2026-12-14 14:30:59",
         "original_dates": {"offers_send_date": "2026-12-22 11:00:00"}, "actual_dates": {"offers_send_date": "2026-12-23 11:00:00"}}
    key = asystent.org("https://asystent.postepowania.pl/org/gmina-dobre/org/gops/postepowania/2377")
    a = asystent.record(o, key, "GOPS", None)
    assert key == "gmina-dobre/org/gops" and a["deadline"] == "2026-12-23T11:00:00"  # przedłużony termin wygrywa
    assert expected_id(a["url"], {}) == a["id"] == "asyst:2377"
    st = Store(tmp_path)
    st.save_state("systemy", {"e-zp.pawlowice.pl": {"system": "finn", "host": "e-zp.pawlowice.pl"}})
    from radar.systemy import own
    got = own(st, "finn", [("https://e-zp.pawlowice.pl/procurements/5/x", {"name": "Gmina Pawłowice", "key": "1"})])
    assert got["e-zp.pawlowice.pl"]["buyer"] == "Gmina Pawłowice"
    assert expected_id("https://e-zp.pawlowice.pl/procurements/5/x", {}) == "finn:e-zp.pawlowice.pl:5"


def test_strona_przetargow_spoza_listy(tmp_path):
    import json
    from radar.sources.marketplanet import tenant
    from radar.store import Store
    from radar.units import all_units
    st = Store(tmp_path)
    (tmp_path / "registry").mkdir(exist_ok=True)
    rows = [{"key": "1", "name": "Szpital", "www": "https://szpital.pl", "platform": "https://zamowienia.szpital-x.pl/"},
            {"key": "2", "name": "Gmina", "www": "https://gmina.pl", "platform": "https://pzp.gmina.pl"}]
    (tmp_path / "registry" / "buyers.jsonl").write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
    st.save_state("systemy", {"zamowienia.szpital-x.pl": {"sprawdzone": "2026-12-21"},
                              "pzp.gmina.pl": {"system": "pzp", "host": "pzp.gmina.pl"}})
    assert [u["bip"] for u in all_units(st)] == ["https://szpital.pl", "https://gmina.pl", "https://zamowienia.szpital-x.pl/"]
    assert tenant("https://zus.ezamawiający.pl/")[0] == "zus.ezamawiajacy.pl"


def test_dzial_na_innym_adresie():
    from bs4 import BeautifulSoup
    from radar.sources import generic as g
    s = BeautifulSoup('<a href="http://mops.kalisz.ibip.pl/public/?id=177980">Zamówienia publiczne</a>'
                      '<a href="https://platformazakupowa.pl/pn/x">Zamówienia publiczne</a>'
                      '<a href="https://bip.znany.pl/zam">Przetargi</a><a href="https://x.pl/">Kontakt</a>'
                      '<a href="https://mops-kalisz.pl/zamowienia">Zamówienia</a>', "lxml")
    g.KNOWN_HOSTS.add("bip.znany.pl")
    assert g.external_sections(s, "https://www.mops-kalisz.pl/index") == ["http://mops.kalisz.ibip.pl/public?id=177980"]
    assert [t for _, t in g._links(s, "https://www.mops-kalisz.pl/index")] == ["Zamówienia"]
    g.KNOWN_HOSTS.clear()


def test_dzial_glebiej(monkeypatch):
    from bs4 import BeautifulSoup
    from radar.sources import generic as g
    pages = {"https://a.pl/mapa": '<a href="/pl/przetargi.html">Przetargi</a><a href="/nab">Nabór</a>',
             "https://b.pl/ogloszenia": '<a href="/x1">Zapytanie ofertowe: wyposażenie szkoły 2026</a>',
             "https://c.pl/aktualnosci": '<a href="/k">Konkurs kolęd</a>'}
    monkeypatch.setattr(g, "_get_page", lambda u: (pages[u], u))
    f = lambda host, href, t: g.deeper_sections(BeautifulSoup(f'<a href="{href}">{t}</a>', "lxml"), host)
    assert f("https://a.pl/", "/mapa", "Mapa strony") == ["https://a.pl/pl/przetargi.html"]
    assert f("https://b.pl/", "/ogloszenia", "Ogłoszenia") == ["https://b.pl/ogloszenia"]
    assert f("https://c.pl/", "/aktualnosci", "Aktualności") == []


def test_dzial_innej_jednostki_na_portalu():
    from radar.sources.generic import _same_unit as f
    assert not f("https://bip.poznan.pl/bip/vii-lo,12/", "https://bip.poznan.pl/bip/zamowienia-publiczne")
    assert f("https://bip.malopolska.pl/ssp", "https://bip.malopolska.pl/ssp,m,1,zamowienia.html")
    assert f("https://www.bip.krakow.pl/?bip_id=280", "https://www.bip.krakow.pl/?bip_id=280&mmi=22999")
    assert not f("http://edukacja.bip.czestochowa.pl/?cid=2641", "http://edukacja.bip.czestochowa.pl/?bip_id=88603&cid=72187")


def test_termin_z_tresci():
    from radar.terminy import find_deadline as f
    p = "2026-12-10"
    assert f("Termin składania ofert: 22.12.2026 r. do godz. 10:00. Otwarcie ofert 22.12.2026 godz. 10:30", p) == "2026-12-22T10:00:00"
    assert f("Oferty należy składać w sekretariacie szkoły do dnia 5 stycznia 2027 r. do godziny 12.00", p) == "2027-01-05T12:00:00"
    assert f("Ofertę proszę złożyć mailem do 2026-12-29", p) == "2026-12-29"
    assert f("Termin realizacji zamówienia: do 31.12.2026", p) is None
    assert f("Składanie ofert przez platformę. Termin wykonania zamówienia: 31.03.2027", p) is None
    assert f("Termin składania ofert: 22.11.2025", p) is None


def test_podzial_dzialu_na_lata():
    from datetime import date
    from radar.sources.generic import NOT_SECTION, SUBCAT
    y = date.today().year
    for t in (f"{y} rok", f"Rok {y}", f"Zamówienia publiczne {y} r.", "Aktualne", "Przetargi aktualne", "Postępowania w toku"):
        assert SUBCAT.search(t), t
    for t in (f"{y - 3} rok", "Aktualności", "Aktualne wydarzenia kulturalne", "Kontakt"):
        assert not SUBCAT.search(t), t
    assert NOT_SECTION.search("Otwarte konkursy ofert") and NOT_SECTION.search("Plany postępowań")


def test_mapa_stany(monkeypatch):
    from datetime import date, timedelta
    from radar import mapa
    from radar.sources import generic as g
    d = (date.today() - timedelta(days=5)).strftime("%d.%m.%Y")
    lorem = "<p>" + "Treść informacyjna działu dla mieszkańców. " * 40 + "</p>"
    sec = {"plat": '<h1>Zamówienia publiczne</h1><p>postępowania prowadzi <a href="https://ur-edu.logintrade.net/rejestracja/ustawowe.html">platforma</a></p>',
           "ok": f'<ul><li>{d} <a href="/z/1">Dostawa mebli szkolnych do świetlicy</a></li></ul>',
           "stare": '<ul><li>01.02.2019 <a href="/z/1">Dostawa mebli szkolnych do świetlicy</a></li></ul>',
           "pusty": "<h1>Zamówienia publiczne</h1>", "tresc": "<h1>Zamówienia publiczne</h1>" + lorem}

    def page(u):
        k = u.split("//")[1].split(".")[0]
        html = f"<main>{sec[k]}</main>" if "/zam" in u else '<a href="/zam">Zamówienia publiczne</a>'
        return g._note(html), u
    monkeypatch.setattr(g, "_get_page", page)
    monkeypatch.setattr(mapa, "signature", lambda h, u: {})
    st = {k: mapa.visit({"www": f"https://{k}.pl/"}) for k in sec}
    assert {k: v["stan"] for k, v in st.items()} == {"plat": "platforma", "ok": "potwierdzone", "stare": "stare",
                                                     "pusty": "dzial_pusty", "tresc": "nieodczytane"}, st


def test_bipy_wylaczone(tmp_path):
    import gzip
    from datetime import date, timedelta
    from radar import dedupe
    from radar.__main__ import ALL
    from radar.store import Store
    dl = (date.today() + timedelta(days=9)).isoformat() + "T10:00:00"
    st = Store(tmp_path)
    for i, s in (("web:a.pl/1", "bip-www"), ("gov:/x", "bip-govpl"), ("pz:1", "platformazakupowa")):
        st.upsert({"id": i, "source": s, "kind": "nowe", "title": f"Dostawa mebli {i}", "buyer": "Gmina A", "deadline": dl,
                   "published": date.today().isoformat(), "url": "https://a.pl/1"})
    st.flush()
    dedupe.build(st, log=lambda *_: None)
    v = gzip.open(tmp_path / "views" / "przetargi.jsonl.gz", "rt", encoding="utf-8").read()
    assert "pz:1" in v and "web:" not in v and "gov:" not in v
    assert not [x for x in ALL if x.startswith("bip-")]
