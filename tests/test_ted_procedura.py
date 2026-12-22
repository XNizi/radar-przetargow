import gzip
import json
from datetime import date

from radar import dedupe
from radar.store import Store


def test_sprostowanie_ted_to_ten_sam_przetarg(tmp_path):
    s = Store(tmp_path)
    for no, proc, dl in (("1-2026", "p1", "2026-12-30"), ("2-2026", "p1", "2027-01-05"), ("3-2026", "p2", "2027-01-05")):
        s.upsert({"id": f"ted:{no}", "source": "ted", "kind": "nowe", "title": "Dostawa leków do apteki szpitalnej",
                  "buyer": "Szpital", "published": "2026-12-20", "deadline": dl, "ext": {"procedure": proc}})
    dedupe.build(s, log=lambda *_: None, today=date(2026, 12, 22))
    with gzip.open(tmp_path / "views" / "przetargi.jsonl.gz", "rt") as fh:
        out = [json.loads(x) for x in fh]
    assert sorted((len(t["zrodla"]), t["deadline"][:10]) for t in out) == [(1, "2027-01-05"), (2, "2027-01-05")]
