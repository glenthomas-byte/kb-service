"""Compaction (plan 13.1 finding, Phase 13): every vector write adds a data fragment and a version that LanceDB keeps
until told otherwise, and every knowledge commit leaves loose git objects. Daily: each vector table is compacted
and its old versions dropped, and the knowledge history is packed (`git gc`). Each area under its own lock, so
nothing is written meanwhile; searches keep working (readers do not lock)."""
import subprocess
from datetime import timedelta
from pathlib import Path

import lancedb

from kb.services.context import ctx
from kb.store import files


def _size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0


KEEP = timedelta(minutes=10)                   # versions a search started just before may still be reading


def _vectors(root: Path, keep: timedelta) -> int:
    """Compact every LanceDB table under `root` (one database per folder holding a model.json)."""
    n = 0
    for meta in sorted(root.rglob("model.json")):
        db = lancedb.connect(str(meta.parent))
        r = db.list_tables()
        for name in list(getattr(r, "tables", r)):
            db.open_table(name).optimize(cleanup_older_than=keep)
            n += 1
    return n


def compact(user_id: str, keep: timedelta = KEEP) -> dict:
    """`keep`: old versions younger than this stay (0 only when nothing else reads, e.g. the benchmark)."""
    c = ctx(user_id)
    out = {"before_bytes": _size(c.kp.root) + _size(c.cp.root)}
    with files.UserLock(c.cp.root):
        out["content_tables"] = _vectors(c.cp.indexes, keep)
    with files.UserLock(c.kp.root):
        out["knowledge_tables"] = _vectors(c.kp.indexes, keep)
        if (c.kp.root / ".git").exists():
            r = subprocess.run(["git", "-C", str(c.kp.root), "gc", "--quiet", "--prune=now"], capture_output=True, text=True)
            out["git_gc"] = "ok" if r.returncode == 0 else r.stderr.strip()[:200]
    out["after_bytes"] = _size(c.kp.root) + _size(c.cp.root)
    return out
