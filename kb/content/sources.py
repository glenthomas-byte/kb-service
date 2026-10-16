"""Sources in the content area: tier files and the source index (plan 3.6, D-019).

source_index.jsonl (derived, append-only): one {id, hash, path} line per write or move; the last line per id wins.
Loaded into memory once per process; compacted by rebuild."""
import hashlib
import threading
from pathlib import Path

from kb.content.layout import ContentPaths
from kb.schema.models import Source
from kb.store import files

_cache: dict[Path, dict] = {}
_cache_lock = threading.Lock()


def source_hash(text: str, pointers: list | None = None) -> str:
    h = hashlib.sha256(text.encode())
    for p in pointers or []:
        h.update(f"|{p.kind}|{p.uri}|{p.hash}".encode())
    return h.hexdigest()


def _index(cp: ContentPaths) -> dict:
    with _cache_lock:
        idx = _cache.get(cp.root)
        if idx is None:
            idx = {"path": {}, "hash": {}, "ext": {}}
            for r in files.read_jsonl(cp.source_index):
                idx["path"][r["id"]] = r["path"]
                idx["hash"][r["hash"]] = r["id"]
                if r.get("ext"):
                    idx["ext"][r["ext"]] = r["id"]
            _cache[cp.root] = idx
        return idx


def forget_cache(cp: ContentPaths) -> None:
    with _cache_lock:
        _cache.pop(cp.root, None)


def index_append(cp: ContentPaths, rows: list[dict]) -> None:
    files.append_jsonl_many(cp.source_index, rows)
    idx = _index(cp)
    for r in rows:
        idx["path"][r["id"]] = r["path"]
        idx["hash"][r["hash"]] = r["id"]
        if r.get("ext"):
            idx["ext"][r["ext"]] = r["id"]


def by_hash(cp: ContentPaths, h: str) -> str | None:
    return _index(cp)["hash"].get(h)


def ext_key(channel: str, external_id: str | None) -> str | None:
    return f"{channel}:{external_id}" if external_id else None


def by_external_id(cp: ContentPaths, channel: str, external_id: str | None) -> str | None:
    k = ext_key(channel, external_id)
    return _index(cp)["ext"].get(k) if k else None


def locate(cp: ContentPaths, source_id: str) -> Path | None:
    for p in (cp.inbox / f"{source_id}.json", cp.staged / f"{source_id}.json"):
        if p.exists():
            return p
    rel = _index(cp)["path"].get(source_id)
    if rel and (cp.root / rel).exists():
        return cp.root / rel
    for p in cp.archive.glob(f"*/*/*/{source_id}.json.zst"):  # index stale: scan
        return p
    return None


def read_file(p: Path) -> Source:
    return Source.model_validate(files.read_zstd_json(p) if p.suffix == ".zst" else files.read_json(p))


def load(cp: ContentPaths, source_id: str) -> Source:
    p = locate(cp, source_id)
    if p is None:
        raise KeyError(source_id)
    return read_file(p)


def iter_all(cp: ContentPaths):
    """(path, source) for every source in every tier, in a stable order."""
    for d in (cp.inbox, cp.staged):
        for p in sorted(d.glob("*.json")):
            yield p, read_file(p)
    for p in sorted(cp.archive.glob("*/*/*/*.json.zst")):
        yield p, read_file(p)
