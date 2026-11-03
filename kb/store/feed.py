"""Change feed (plan 1.10): one line per mutation, with a monotonic sequence number per area.

A feed is one file (`feed.jsonl`, the content area) or a folder of pieces named by their first sequence number
(`feed/000000000001.jsonl`, the knowledge area, D-039 item 5): the knowledge area is in git, and one growing file was
re-read and stored again by every commit (47 MB at 75k messages). A new piece starts once the newest passes
`storage.feed_piece_bytes`, so a commit only touches a small file. A `feed.jsonl` from before is the first piece
until the next append moves it into the folder."""
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Iterator

from pydantic import Field

from kb import config
from kb.schema.models import Model, Timestamp
from kb.store import files


class FeedOp(StrEnum):
    entity_created = "entity.created"
    entity_updated = "entity.updated"
    entity_merged = "entity.merged"
    entity_split = "entity.split"
    entity_tombstoned = "entity.tombstoned"
    entity_restored = "entity.restored"              # a removed entry brought back (undo, Phase 13)
    entity_retyped = "entity.retyped"                # the type changed in place (Phase 10)
    link_created = "link.created"
    link_closed = "link.closed"
    link_retracted = "link.retracted"
    link_disputed = "link.disputed"
    link_confirmed = "link.confirmed"                # a claim confirmed (by the owner or by another message)
    event_appended = "event.appended"
    series_changed = "series.changed"                # a recurring schedule added, ended or withdrawn
    source_created = "source.created"
    source_moved = "source.moved"
    source_archived = "source.archived"
    source_disputed = "source.disputed"
    source_removed = "source.removed"                # removed by the owner (Phase 13)
    source_restored = "source.restored"
    schema_changed = "schema.changed"
    proposal_confirmed = "proposal.confirmed"
    proposal_rejected = "proposal.rejected"
    proposal_auto_applied = "proposal.auto_applied"  # ordinary items stored without review (D-015)
    proposal_undone = "proposal.undone"


class FeedEntry(Model):
    ts: Timestamp
    seq: int = 0                              # assigned by append_feed
    op: FeedOp
    ids: dict[str, str] = Field(default_factory=dict)
    proposal_id: str | None = None
    by: str
    git: str | None = None


def _pieces(feed_path: Path) -> list[Path]:
    if feed_path.suffix == ".jsonl":
        return [feed_path] if feed_path.exists() else []
    legacy = feed_path.with_suffix(".jsonl")
    return ([legacy] if legacy.exists() else []) + (sorted(feed_path.glob("*.jsonl")) if feed_path.exists() else [])


def _piece_name(seq: int) -> str:
    return f"{seq:012d}.jsonl"


def last_seq(feed_path: Path) -> int:
    for p in reversed(_pieces(feed_path)):
        last = files.last_jsonl(p)
        if last:
            return int(last["seq"])
    return 0


def append_feed(feed_path: Path, entries: list[FeedEntry]) -> tuple[int, int]:
    """Assign the next sequence numbers and append. Caller holds the area lock. Returns (first, last) seq."""
    if not entries:
        n = last_seq(feed_path)
        return n, n
    start = last_seq(feed_path) + 1
    for i, e in enumerate(entries):
        e.seq = start + i
    target = feed_path
    if feed_path.suffix != ".jsonl":
        legacy = feed_path.with_suffix(".jsonl")
        if legacy.exists():                         # from before the pieces: becomes the first one
            first = files.read_jsonl(legacy)
            row = next(first, None)
            if row is None:
                legacy.unlink()
            else:
                files.move_atomic(legacy, feed_path / _piece_name(int(row["seq"])))
        pieces = _pieces(feed_path)
        piece_max = int(config.get("storage", "feed_piece_bytes", default=1_000_000))
        target = pieces[-1] if pieces and pieces[-1].stat().st_size < piece_max else feed_path / _piece_name(start)
        target.parent.mkdir(parents=True, exist_ok=True)
    files.append_jsonl_many(target, entries)
    return start, start + len(entries) - 1


def read_feed(feed_path: Path, since_seq: int = 0) -> Iterator[FeedEntry]:
    pieces = _pieces(feed_path)
    for i, p in enumerate(pieces):
        nxt = pieces[i + 1] if i + 1 < len(pieces) else None
        if nxt is not None and int(nxt.stem) <= since_seq + 1:
            continue                                # every entry in this piece is at or before since_seq
        for row in files.read_jsonl(p):
            if row.get("seq", 0) > since_seq:
                yield FeedEntry.model_validate(row)


def entry(op: FeedOp, by: str, ts: datetime, proposal_id: str | None = None, **ids: str) -> FeedEntry:
    return FeedEntry(ts=ts, op=op, ids={k: v for k, v in ids.items() if v}, proposal_id=proposal_id, by=by)
