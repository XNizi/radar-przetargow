"""Magazyn danych w repo z danymi: pliki JSONL (czytelne diffy w gicie).

Układ katalogu danych:
  notices/RRRR/MM/DD.jsonl.gz  ogłoszenia, wg dnia pierwszego zauważenia (gzip:
                               małe pliki, GitHub nie przyjmuje plików > 100 MB)
  registry/units.jsonl    rejestr zamawiających (BIP, NIP, region)
  state/*.json            stan zbieraczy (np. ostatnio sprawdzony dzień)
  digest/RRRR-MM-DD.md    dzienne zestawienie nowych ogłoszeń
"""
import gzip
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
        self.touched: set[str] = set()
        self._load()

    # ---------- ogłoszenia ----------
    def _day_path(self, day: str) -> Path:
        y, m, d = day.split("-")
        return self.root / "notices" / y / m / f"{d}.jsonl.gz"

    def _load(self):
        nd = self.root / "notices"
        for f in sorted(nd.glob("*/*/*.jsonl.gz")):
            day = f"{f.parent.parent.name}-{f.parent.name}-{f.name[:2]}"
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        rec = json.loads(line)
                        self._index[rec["id"]] = (day, rec)
        # stary format: notices/RRRR-MM.jsonl - przenosimy do plików dziennych
        self._legacy = sorted(nd.glob("*.jsonl"))
        for f in self._legacy:
            with f.open(encoding="utf-8") as fh:
                for line in fh:
                    if line.strip():
                        rec = json.loads(line)
                        day = (rec.get("first_seen") or "1970-01-01")[:10]
                        self._index[rec["id"]] = (day, rec)
                        self._dirty.add(day)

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
                self.touched.add(rec["id"])
            return False
        day = ts[:10]
        rec["first_seen"] = ts
        rec["updated"] = ts
        self._index[rec["id"]] = (day, rec)
        self._dirty.add(day)
        self.new_ids.append(rec["id"])
        self.touched.add(rec["id"])
        return True

    # ---------- równoległe przebiegi: eksport i scalanie ----------
    def export(self, path) -> int:
        """Zapisuje ogłoszenia dodane/zmienione w tym przebiegu do pliku JSONL."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as fh:
            for i in sorted(self.touched):
                fh.write(json.dumps(self._index[i][1], ensure_ascii=False) + "\n")
        return len(self.touched)

    def absorb(self, rec: dict) -> bool:
        """Dołącza ogłoszenie z innego przebiegu (zachowuje jego first_seen). True = nowe."""
        old = self._index.get(rec["id"])
        if old:
            day, cur = old
            changed = False
            for k, v in rec.items():
                if k == "first_seen" or v in (None, "", []):
                    continue
                if cur.get(k) != v:
                    cur[k] = v
                    changed = True
            if changed:
                self._dirty.add(day)
            return False
        day = (rec.get("first_seen") or now_iso())[:10]
        self._index[rec["id"]] = (day, rec)
        self._dirty.add(day)
        self.new_ids.append(rec["id"])
        return True

    def flush(self):
        by_day: dict[str, list[dict]] = {}
        for day, rec in self._index.values():
            if day in self._dirty:
                by_day.setdefault(day, []).append(rec)
        for day, recs in by_day.items():
            recs.sort(key=lambda r: (r["first_seen"], r["id"]))
            path = self._day_path(day)
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            # mtime=0 - ten sam wynik daje ten sam plik, więc git nie widzi fałszywych zmian
            with open(tmp, "wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz:
                for r in recs:
                    gz.write((json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8"))
            tmp.replace(path)
        for f in self._legacy:
            f.unlink(missing_ok=True)
        self._legacy = []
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
