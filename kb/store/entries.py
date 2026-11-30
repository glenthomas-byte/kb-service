"""Entries list (derived, D-039 item 3): one row per live entry at knowledge/indexes/entries.json — what the web
Memory page and `list_nodes` show (name, type, nicknames, first line, counts, last change). Listing read every entry
file, which got slower with every person, company and topic added (954 ms at 50k messages).

Kept by `commit` (every entry it writes), rebuilt by `rebuild`, built on first use when missing."""
from pathlib import Path

from kb.schema.models import Entity
from kb.store import files, nodes
from kb.store.layout import KnowledgePaths


def path(kp: KnowledgePaths) -> Path:
    return kp.indexes / "entries.json"


def row(e: Entity) -> dict:
    return {"type": e.type, "name": e.name, "aliases": e.aliases, "summary": e.summary.split("\n")[0][:200],
            "context": getattr(e, "context", None),
            "facts": sum(1 for l in e.links if l.status.value != "retracted"),
            "claims": sum(1 for l in e.links if l.status.value == "proposed") + sum(
                len(v) for v in (e.claims or {}).values()),
            "updated_at": e.updated_at.isoformat()}


def build(kp: KnowledgePaths, entities=None) -> dict[str, dict]:
    if entities is None:
        entities = (nodes._read(p) for p in nodes.iter_node_paths(kp))
    rows = {e.id: row(e) for e in entities if not e.tombstone}
    files.write_json(path(kp), dict(sorted(rows.items())))
    return rows


def read(kp: KnowledgePaths) -> dict[str, dict]:
    p = path(kp)
    return files.read_json(p) if p.exists() else build(kp)


def update(kp: KnowledgePaths, entities) -> None:
    """After `entities` were written (caller holds the knowledge lock)."""
    if not entities:
        return
    rows = read(kp)
    for e in entities:
        if e.tombstone:
            rows.pop(e.id, None)
        else:
            rows[e.id] = row(e)
    files.write_json(path(kp), dict(sorted(rows.items())))
