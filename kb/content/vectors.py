"""Content vectors (plan 1.8, D-019): passage vectors per year (D-016) and the hot table for inbox/staged."""
from pathlib import Path

import pyarrow as pa

from kb.store.vectors import VectorStore, _q


class ContentVectors:
    def __init__(self, chunks_dir: Path, hot_dir: Path, model: str, dims: int):
        self.chunks = VectorStore(chunks_dir, model, dims)
        self.hot = VectorStore(hot_dir, model, dims)
        self.chunk_schema = pa.schema([pa.field("chunk_id", pa.string()), pa.field("source_id", pa.string()),
                                       pa.field("node_ids", pa.list_(pa.string())), pa.field("year", pa.int32()),
                                       pa.field("text_hash", pa.string()),
                                       pa.field("vector", pa.list_(pa.float32(), dims))])
        self.hot_schema = pa.schema([pa.field("source_id", pa.string()), pa.field("received_at", pa.string()),
                                     pa.field("vector", pa.list_(pa.float32(), dims))])

    def upsert_chunks(self, year: int, rows: list[dict]) -> None:
        self.chunks.upsert(str(year), rows, "chunk_id", self.chunk_schema)

    def delete_chunks_by_source(self, source_id: str) -> None:
        for name in self.chunks.table_names():
            self.chunks.delete(name, f"source_id = {_q(source_id)}")

    def search_chunks(self, vector, k: int = 10, years: list[int] | None = None,
                      source_ids: list[str] | None = None) -> list[dict]:
        names = [str(y) for y in years] if years else self.chunks.table_names()
        where = "source_id IN (" + ", ".join(_q(s) for s in source_ids) + ")" if source_ids else None
        hits = [h for n in names for h in self.chunks.search(n, vector, k, where)]
        return sorted(hits, key=lambda h: (-h["score"], h["chunk_id"]))[:k]

    def hot_upsert(self, rows: list[dict]) -> None:
        self.hot.upsert("hot", rows, "source_id", self.hot_schema)

    def hot_delete(self, source_ids: list[str]) -> None:
        if source_ids:
            self.hot.delete("hot", "source_id IN (" + ", ".join(_q(s) for s in source_ids) + ")")

    def hot_search(self, vector, k: int = 10) -> list[dict]:
        return self.hot.search("hot", vector, k)

    def hot_prune(self, older_than_iso: str) -> None:
        self.hot.delete("hot", f"received_at < {_q(older_than_iso)}")

    def digest(self) -> dict[str, str]:
        out = {f"chunks/{n}": self.chunks.digest(n, "chunk_id") for n in self.chunks.table_names()}
        out.update({f"hot/{n}": self.hot.digest(n, "source_id") for n in self.hot.table_names()})
        return out
