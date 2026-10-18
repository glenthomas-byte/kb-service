"""Entity vectors for the knowledge area (plan 1.8): knowledge/indexes/vectors, one LanceDB table per entity type.

Determinism is defined on row content: `table_digest` sorts rows by key and hashes their values."""
import hashlib
import json
import shutil
from datetime import timedelta
from pathlib import Path

import lancedb
import pyarrow as pa

from kb.embed.base import EmbeddingModelMismatch


def _schema(dims: int) -> pa.Schema:
    return pa.schema([pa.field("id", pa.string()), pa.field("vector", pa.list_(pa.float32(), dims)),
                      pa.field("summary_hash", pa.string())])


COMPACT_EVERY = 500                     # table versions between compactions during writes
COMPACT_KEEP = timedelta(minutes=10)     # versions a running search may still read


class VectorStore:
    """A directory of LanceDB tables with a recorded model and dimension."""

    def __init__(self, path: Path, model: str, dims: int):
        self.path, self.model, self.dims = Path(path), model, dims
        self.path.mkdir(parents=True, exist_ok=True)
        meta = self.path / "model.json"
        if meta.exists():
            m = json.loads(meta.read_text())
            if m != {"model": model, "dimensions": dims}:
                raise EmbeddingModelMismatch(f"{self.path}: vectors were made with {m}, not {model}/{dims}; run `kb rebuild`")
        else:
            meta.write_text(json.dumps({"model": model, "dimensions": dims}, sort_keys=True))
        self.db = lancedb.connect(str(self.path))

    def table_names(self) -> list[str]:
        r = self.db.list_tables()
        names = list(getattr(r, "tables", r))
        while getattr(r, "page_token", None):              # paginated listing
            r = self.db.list_tables(page_token=r.page_token)
            names += list(r.tables)
        return sorted(names)

    def _table(self, name: str, schema: pa.Schema):
        if name in self.table_names():
            return self.db.open_table(name)
        return self.db.create_table(name, schema=schema)

    def upsert(self, name: str, rows: list[dict], key: str, schema: pa.Schema) -> None:
        if not rows:
            return
        rows = sorted(rows, key=lambda r: r[key])
        t = self._table(name, schema)
        data = pa.Table.from_pylist(rows, schema=schema)
        t.merge_insert(key).when_matched_update_all().when_not_matched_insert_all().execute(data)
        if t.version % COMPACT_EVERY == 0:          # a big import does not wait for the daily job (Phase 13 finding)
            import warnings
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                t.optimize(cleanup_older_than=COMPACT_KEEP)

    def add(self, name: str, rows: list[dict], schema: pa.Schema) -> None:
        """Append rows that are known to be new (rebuild fills empty tables): no merge, little memory."""
        if rows:
            self._table(name, schema).add(pa.Table.from_pylist(rows, schema=schema))

    def delete(self, name: str, where: str) -> None:
        if name in self.table_names():
            self.db.open_table(name).delete(where)

    def search(self, name: str, vector: list[float], k: int, where: str | None = None) -> list[dict]:
        if name not in self.table_names():
            return []
        q = self.db.open_table(name).search(vector).distance_type("cosine").limit(k)
        if where:
            q = q.where(where, prefilter=True)
        rows = q.to_list()
        return [{**{c: v for c, v in r.items() if c not in ("vector", "_distance")},
                 "score": 1.0 - float(r["_distance"])} for r in rows]

    def rows(self, name: str) -> list[dict]:
        if name not in self.table_names():
            return []
        return self.db.open_table(name).to_arrow().to_pylist()

    def digest(self, name: str, key: str) -> str:
        h = hashlib.sha256()
        for r in sorted(self.rows(name), key=lambda r: r[key]):
            r = {c: ([round(float(x), 6) for x in v] if c == "vector" else v) for c, v in r.items()}
            h.update(json.dumps(r, sort_keys=True).encode())
        return h.hexdigest()

    def drop_all(self) -> None:
        if self.path.exists():
            shutil.rmtree(self.path)
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "model.json").write_text(json.dumps({"model": self.model, "dimensions": self.dims}, sort_keys=True))
        self.db = lancedb.connect(str(self.path))


def _q(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


class EntityVectors:
    def __init__(self, path: Path, model: str, dims: int):
        self.store = VectorStore(path, model, dims)
        self.schema = _schema(dims)

    def upsert(self, type_: str, rows: list[tuple[str, list[float], str]]) -> None:
        self.store.upsert(type_, [{"id": i, "vector": v, "summary_hash": h} for i, v, h in rows], "id", self.schema)

    def delete(self, type_: str, ids: list[str]) -> None:
        if ids:
            self.store.delete(type_, "id IN (" + ", ".join(_q(i) for i in ids) + ")")

    def search(self, vector: list[float], k: int = 10, type_: str | None = None) -> list[tuple[str, str, float]]:
        names = [type_] if type_ else self.store.table_names()
        hits = [(n, r["id"], r["score"]) for n in names for r in self.store.search(n, vector, k)]
        return sorted(hits, key=lambda x: (-x[2], x[1]))[:k]

    def hashes(self, type_: str) -> dict[str, str]:
        return {r["id"]: r["summary_hash"] for r in self.store.rows(type_)}

    def digest(self) -> dict[str, str]:
        return {n: self.store.digest(n, "id") for n in self.store.table_names()}
