"""Mentions index (plan 3.3, D-020): content/indexes/mentions/<entity_id>.jsonl, one line per (entity, source):
{source_id, received_at, channel, how}. Answers "which messages involve this entity?" without scanning.

Derived from the sources' `mentions` plus the merges and deletions in the knowledge feed (read by the caller and
passed in — content never reads knowledge files, D-019). _merged.json remembers dropped → kept so a late write for
a merged-away id lands on the kept one. Writes happen under the content lock."""
import json
import shutil
from datetime import datetime
from pathlib import Path

from kb import timeutil
from kb.content.layout import ContentPaths
from kb.schema.models import ContentManifest, Source
from kb.store import feed as feed_mod
from kb.store import files

CURSOR = "knowledge_feed"
_REDIRECTS = "_merged.json"


def _path(cp: ContentPaths, entity_id: str) -> Path:
    return cp.mentions / f"{entity_id}.jsonl"


def _redirects(cp: ContentPaths) -> dict[str, str]:
    p = cp.mentions / _REDIRECTS
    return json.loads(p.read_text()) if p.exists() else {}


def _final(redirects: dict[str, str], eid: str) -> str:
    seen = set()
    while eid in redirects and eid not in seen:
        seen.add(eid)
        eid = redirects[eid]
    return eid


def lines_for(s: Source, entity_ids: set[str] | None = None) -> dict[str, dict]:
    """entity id → index line, for this source's mentions (or only those in `entity_ids`)."""
    out = {}
    for m in s.mentions:
        if (entity_ids is None or m.entity_id in entity_ids) and m.entity_id not in out:
            out[m.entity_id] = {"source_id": s.id, "received_at": timeutil.iso(s.received_at),
                                "channel": s.channel, "how": m.how}
    return out


def append(cp: ContentPaths, s: Source, old: Source | None = None) -> int:
    """Add lines for mentions the source did not have before. Returns the number of lines written."""
    before = {m.entity_id for m in old.mentions} if old else set()
    new = lines_for(s, {m.entity_id for m in s.mentions} - before)
    if not new:
        return 0
    redirects = _redirects(cp)
    for eid, line in new.items():
        files.append_jsonl_many(_path(cp, _final(redirects, eid)), [line])
    return len(new)


def drop_source(cp: ContentPaths, s: Source) -> int:
    """Remove this source's lines from the files of the entities it mentions (a removed message, Phase 13)."""
    redirects, n = _redirects(cp), 0
    for eid in {_final(redirects, m.entity_id) for m in s.mentions}:
        p = _path(cp, eid)
        if not p.exists():
            continue
        rows = list(files.read_jsonl(p))
        keep = [r for r in rows if r["source_id"] != s.id]
        if len(keep) != len(rows):
            files.write_atomic(p, "".join(json.dumps(r, sort_keys=True) + "\n" for r in keep).encode())
            n += len(rows) - len(keep)
    return n


def restore_entity(cp: ContentPaths, entity_id: str) -> int:
    """A removed entry brought back: its lines again, from the sources that still name it (scans every source)."""
    from kb.content import sources as src_mod
    lines = [l for _, s in src_mod.iter_all(cp) for eid, l in lines_for(s, {entity_id}).items()]
    if lines:
        files.append_jsonl_many(_path(cp, _final(_redirects(cp), entity_id)), lines)
    return len(lines)


def sources(cp: ContentPaths, entity_id: str, since: datetime | None = None, until: datetime | None = None,
            channels: list[str] | None = None, limit: int | None = None) -> list[dict]:
    """The messages involving an entity, newest first, one row per source (how = first way it was found)."""
    eid = _final(_redirects(cp), entity_id)
    lo = timeutil.iso(since) if since else None
    hi = timeutil.iso(until) if until else None
    want = {c.lower() for c in channels} if channels else None
    rows: dict[str, dict] = {}
    for r in files.read_jsonl(_path(cp, eid)):
        if (lo and r["received_at"] < lo) or (hi and r["received_at"] > hi) or \
                (want and r["channel"].lower() not in want):
            continue
        rows.setdefault(r["source_id"], r)
    out = sorted(rows.values(), key=lambda r: (r["received_at"], r["source_id"]), reverse=True)
    return out[:limit] if limit else out


def apply_knowledge_feed(cp: ContentPaths, entries: list[feed_mod.FeedEntry]) -> dict[str, int]:
    """Follow merges (dropped id's lines move to the kept id) and deletions (lines removed); advance the cursor."""
    F = feed_mod.FeedOp
    manifest = files.read_json(cp.manifest, ContentManifest)
    cursor = int(manifest.cursors.get(CURSOR, 0))
    redirects = _redirects(cp)
    done = {"merged": 0, "tombstoned": 0}
    last = cursor
    for e in entries:
        if e.seq <= cursor:
            continue
        last = max(last, e.seq)
        eid = e.ids.get("entity")
        if not eid:
            continue
        if e.op == F.entity_merged and e.ids.get("into"):
            into = _final(redirects, e.ids["into"])
            if into == eid:
                continue
            redirects[eid] = into
            src = _path(cp, eid)
            if src.exists():
                have = {r["source_id"] for r in files.read_jsonl(_path(cp, into))}
                files.append_jsonl_many(_path(cp, into),
                                        [r for r in files.read_jsonl(src) if r["source_id"] not in have])
                src.unlink()
            done["merged"] += 1
        elif e.op == F.entity_tombstoned:
            _path(cp, eid).unlink(missing_ok=True)
            done["tombstoned"] += 1
        elif e.op == F.entity_restored:
            _path(cp, eid).unlink(missing_ok=True)
            restore_entity(cp, eid)
            done["restored"] = done.get("restored", 0) + 1
    if done["merged"]:
        cp.mentions.mkdir(parents=True, exist_ok=True)
        files.write_atomic(cp.mentions / _REDIRECTS, json.dumps(redirects, sort_keys=True, indent=1).encode())
    if last != cursor:
        manifest.cursors = {**manifest.cursors, CURSOR: str(last)}
        files.write_json(cp.manifest, manifest)
    return done


def reset(cp: ContentPaths) -> None:
    """Rebuild: start empty and forget the knowledge-feed cursor so every merge is applied again."""
    if cp.mentions.exists():
        shutil.rmtree(cp.mentions)
    manifest = files.read_json(cp.manifest, ContentManifest)
    manifest.cursors = {k: v for k, v in manifest.cursors.items() if k != CURSOR}
    files.write_json(cp.manifest, manifest)


def build(cp: ContentPaths, lines: dict[str, list[dict]]) -> int:
    """Write every index file in one pass (rebuild). `lines`: entity id → lines from lines_for()."""
    for eid, ls in lines.items():
        ls.sort(key=lambda r: (r["received_at"], r["source_id"]))
        files.write_atomic(_path(cp, eid), "".join(json.dumps(l, sort_keys=True) + "\n" for l in ls).encode())
    return len(lines)
