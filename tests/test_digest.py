from datetime import date

from radar import digest
from radar.store import Store


def test_drugi_przebieg_nie_kasuje_pierwszego(tmp_path):
    def rec(i):
        return {"id": f"bk:{i}", "source": "bk", "kind": "nowe", "title": f"Dostawa mebli {i}",
                "deadline": "2099-01-01", "url": "https://example.pl"}
    s = Store(tmp_path)
    s.upsert(rec(1))
    s._index["bk:1"][1]["first_seen"] = date.today().isoformat() + "T01:00:00+00:00"
    s.flush()
    s = Store(tmp_path)
    s.upsert(rec(2))
    digest.write(s)
    out = (tmp_path / "digest" / "pelne" / f"{date.today().isoformat()}.md").read_text()
    assert "Dostawa mebli 1" in out and "Dostawa mebli 2" in out
