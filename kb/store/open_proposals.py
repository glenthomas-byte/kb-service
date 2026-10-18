"""Open proposals (derived, plan 13.1 finding): the ids of proposals still open, at
knowledge/indexes/open_proposals.json. Proposals grow by about one per message and are never removed, and many
places only want the few still open (what waits for the owner, claims, schema suggestions); they read these files
instead of every proposal ever made — the scan made storing each message slower as memory grew.

Kept by `commit` (every proposal it writes), rebuilt by `rebuild`, built on first use when missing."""
from pathlib import Path

from kb.store import files
from kb.store.layout import KnowledgePaths


def path(kp: KnowledgePaths) -> Path:
    return kp.indexes / "open_proposals.json"


def build(kp: KnowledgePaths) -> list[str]:
    d = kp.record_dir("proposals")
    ids = sorted(p.stem for p in d.glob("*.json") if files.read_json(p).get("status") == "open") if d.exists() else []
    files.write_json(path(kp), ids)
    return ids


def read(kp: KnowledgePaths) -> list[str]:
    p = path(kp)
    return files.read_json(p) if p.exists() else build(kp)


def update(kp: KnowledgePaths, proposals) -> None:
    """After `proposals` were written (caller holds the knowledge lock)."""
    if not proposals:
        return
    ids = set(read(kp))
    for q in proposals:
        (ids.add if q.status == "open" else ids.discard)(q.id)
    files.write_json(path(kp), sorted(ids))
