"""Magazyn danych w repo z danymi: pliki JSONL (czytelne diffy w gicie).

Układ katalogu danych:
  notices/RRRR-MM.jsonl   ogłoszenia, wg miesiąca pierwszego zauważenia
  registry/units.jsonl    rejestr zamawiających (BIP, NIP, region)
  state/*.json            stan zbieraczy (np. ostatnio sprawdzony dzień)
  digest/RRRR-MM-DD.md    dzienne zestawienie nowych ogłoszeń
"""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

FIELDS = (
    "id", "source", "kind", "title", "buyer", "buyer_nip", "city", "province",
    "cpv", "published", "deadline", "url", "docs_url", "ext", "first_seen",
    "updated",
)


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Store:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        for sub in ("notices", "registry", "state", "digest"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self._index: dict[str, tuple[str, dict]] = {}
        self._dirty: set[str] = set()
        self.new_ids: list[str] = []
        self._load()

    # ---------- ogłoszenia ----------
    def _load(self):
        for f in sorted((self.root / "notices").glob("*.jsonl")):
            month = f.stem
            with f.open(encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line:
                        rec = json.loads(line)
                        self._index[rec["id"]] = (month, rec)

    def has(self, nid: str) -> bool:
        return nid in self._index

    def get(self, nid: str) -> dict | None:
        hit = self._index.get(nid)
        return hit[1] if hit else None

    def upsert(self, rec: dict) -> bool:
        """Zapisuje ogłoszenie. Zwraca True, jeśli jest nowe."""
        rec = {k: rec.get(k) for k in FIELDS}
        ts = now_iso()
        old = self._index.get(rec["id"])
        if old:
            month, cur = old
            changed = False
            for k, v in rec.items():
                if k in ("first_seen", "updated") or v in (None, "", []):
                    continue
                if cur.get(k) != v:
                    cur[k] = v
                    changed = True
            if changed:
                cur["updated"] = ts
                self._dirty.add(month)
            return False
        month = ts[:7]
        rec["first_seen"] = ts
        rec["updated"] = ts
        self._index[rec["id"]] = (month, rec)
        self._dirty.add(month)
        self.new_ids.append(rec["id"])
        return True

    def flush(self):
        by_month: dict[str, list[dict]] = {}
        for month, rec in self._index.values():
            if month in self._dirty:
                by_month.setdefault(month, []).append(rec)
        for month, recs in by_month.items():
            recs.sort(key=lambda r: (r["first_seen"], r["id"]))
            path = self.root / "notices" / f"{month}.jsonl"
            tmp = path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as fh:
                for r in recs:
                    fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
            tmp.replace(path)
        self._dirty.clear()

    def new_records(self) -> list[dict]:
        return [self._index[i][1] for i in self.new_ids]

    # ---------- stan ----------
    def state(self, name: str) -> dict:
        p = self.root / "state" / f"{name}.json"
        if p.exists():
            return json.loads(p.read_text(encoding="utf-8"))
        return {}

    def save_state(self, name: str, data: dict):
        p = self.root / "state" / f"{name}.json"
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1, sort_keys=True),
                     encoding="utf-8")

    # ---------- rejestr ----------
    def registry_path(self) -> Path:
        return self.root / "registry" / "units.jsonl"

    def load_registry(self) -> dict[int, dict]:
        p = self.registry_path()
        out = {}
        if p.exists():
            for line in p.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    u = json.loads(line)
                    out[u["id"]] = u
        return out

    def save_registry(self, units: dict[int, dict]):
        p = self.registry_path()
        tmp = p.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for uid in sorted(units):
                fh.write(json.dumps(units[uid], ensure_ascii=False, sort_keys=True) + "\n")
        tmp.replace(p)
