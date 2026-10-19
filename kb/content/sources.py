"""Sources in the content area: tier files and the source index (plan 3.6, D-019).

source_index.jsonl (derived, append-only): one {id, hash, path, ext?, ctx?} line per write or move; the last line per
id wins. ctx = channel + context_ref (the thread), so earlier messages of a thread are found without scanning.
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
            idx = {"path": {}, "hash": {}, "ext": {}, "ctx": {}}
            for r in files.read_jsonl(cp.source_index):
                _add(idx, r)
            _cache[cp.root] = idx
        return idx


def _add(idx: dict, r: dict) -> None:
    idx["path"][r["id"]] = r["path"]
    idx["hash"][r["hash"]] = r["id"]
    if r.get("ext"):
        idx["ext"][r["ext"]] = r["id"]
    if r.get("ctx"):
        ids = idx["ctx"].setdefault(r["ctx"], [])
        if r["id"] not in ids:
            ids.append(r["id"])


def index_row(cp: ContentPaths, s: Source, path: Path) -> dict:
    return {"id": s.id, "hash": s.hash, "path": cp.rel(path),
            **({"ext": ext_key(s.channel, s.external_id)} if s.external_id else {}),
            **({"ctx": ctx_key(s.channel, s.context_ref)} if s.context_ref else {})}


def forget_cache(cp: ContentPaths) -> None:
    with _cache_lock:
        _cache.pop(cp.root, None)


def index_append(cp: ContentPaths, rows: list[dict]) -> None:
    files.append_jsonl_many(cp.source_index, rows)
    idx = _index(cp)
    for r in rows:
        _add(idx, r)


def by_hash(cp: ContentPaths, h: str) -> str | None:
    return _index(cp)["hash"].get(h)


def ext_key(channel: str, external_id: str | None) -> str | None:
    return f"{channel}:{external_id}" if external_id else None


def ctx_key(channel: str, context_ref: str | None) -> str | None:
    return f"{channel}:{context_ref}" if context_ref else None


def thread(cp: ContentPaths, channel: str, context_ref: str | None) -> list[str]:
    """Ids of the sources in the same thread, in the order they were stored."""
    k = ctx_key(channel, context_ref)
    idx = _index(cp)
    return [i for i in idx["ctx"].get(k, []) if not idx["path"].get(i, "").startswith("removed/")] if k else []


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
    p = cp.removed / f"{source_id}.json.zst"
    return p if p.exists() else None


def read_file(p: Path) -> Source:
    return Source.model_validate(files.read_zstd_json(p) if p.suffix == ".zst" else files.read_json(p))


def load(cp: ContentPaths, source_id: str, include_removed: bool = False) -> Source:
    """A removed message (Phase 13) is not found unless asked for: it is out of memory, only undo reads it."""
    p = locate(cp, source_id)
    if p is None or (not include_removed and p.parent == cp.removed):
        raise KeyError(source_id)
    return read_file(p)


def iter_removed(cp: ContentPaths):
    """(path, source) for every removed source (Phase 13): not indexed, but known so it is not imported again."""
    for p in sorted(cp.removed.glob("*.json.zst")) if cp.removed.exists() else []:
        yield p, read_file(p)


def iter_all(cp: ContentPaths):
    """(path, source) for every source in every tier, in a stable order (removed ones: iter_removed)."""
    for d in (cp.inbox, cp.staged):
        for p in sorted(d.glob("*.json")):
            yield p, read_file(p)
    for p in sorted(cp.archive.glob("*/*/*/*.json.zst")):
        yield p, read_file(p)
