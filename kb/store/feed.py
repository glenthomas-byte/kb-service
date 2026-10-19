"""Change feed (plan 1.10): one line per mutation, with a monotonic sequence number per area."""
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Iterator

from pydantic import Field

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


def last_seq(feed_path: Path) -> int:
    last = files.last_jsonl(feed_path)
    return int(last["seq"]) if last else 0


def append_feed(feed_path: Path, entries: list[FeedEntry]) -> tuple[int, int]:
    """Assign the next sequence numbers and append. Caller holds the area lock. Returns (first, last) seq."""
    if not entries:
        n = last_seq(feed_path)
        return n, n
    start = last_seq(feed_path) + 1
    for i, e in enumerate(entries):
        e.seq = start + i
    files.append_jsonl_many(feed_path, entries)
    return start, start + len(entries) - 1


def read_feed(feed_path: Path, since_seq: int = 0) -> Iterator[FeedEntry]:
    for row in files.read_jsonl(feed_path):
        if row.get("seq", 0) > since_seq:
            yield FeedEntry.model_validate(row)


def entry(op: FeedOp, by: str, ts: datetime, proposal_id: str | None = None, **ids: str) -> FeedEntry:
    return FeedEntry(ts=ts, op=op, ids={k: v for k, v in ids.items() if v}, proposal_id=proposal_id, by=by)
