"""Other services (plan 2.5): capture, feed_read, query_schema, export, and Phase 5/14 stubs."""
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from kb import config, timeutil
from kb.content import sources as src_mod
from kb.content.store import ContentCommitSet, commit_content
from kb.ids import uuid7
from kb.retrieve import query_plan as qp
from kb.schema.models import ContentPointer, Source
from kb.services.context import ctx, embedder
from kb.services.errors import KbError
from kb.store import feed as feed_mod
from kb.store import git
from kb.tasks.models import LLMTask


class CaptureOut(BaseModel):
    source_id: str
    tier: str
    duplicate: bool = False
    tasks: list[LLMTask] = Field(default_factory=list)      # AI tasks for the caller to do now (Phase 3: triage)


def capture(user_id: str, text: str, channel: str = "chat", priority: Literal["high", "normal"] = "high",
            reference_time: str | None = None, context_ref: str | None = None, author: str | None = None,
            content_pointers: list[ContentPointer] | None = None) -> CaptureOut:
    c = ctx(user_id)
    if not text.strip():
        raise KbError("validation", "text is empty")
    h = src_mod.source_hash(text, content_pointers)
    existing = src_mod.by_hash(c.cp, h)
    if existing and src_mod.locate(c.cp, existing):
        s = src_mod.load(c.cp, existing)
        return CaptureOut(source_id=s.id, tier=s.tier, duplicate=True)
    s = Source(id=uuid7(), tier="inbox", channel=channel, priority=priority, received_at=timeutil.now_utc(),
               reference_time=reference_time, context_ref=context_ref, author=author, text=text,
               content_pointers=content_pointers or [], hash=h)
    commit_content(ContentCommitSet(user_id=user_id, reason="capture", by="user", sources_put=[s]), embedder=embedder())
    return CaptureOut(source_id=s.id, tier="inbox")


class FeedOut(BaseModel):
    entries: list[feed_mod.FeedEntry]
    next_since_seq: int


def feed_read(user_id: str, since_seq: int = 0, limit: int = 100,
              area: Literal["knowledge", "content"] = "knowledge") -> FeedOut:
    c = ctx(user_id)
    path = c.kp.feed if area == "knowledge" else c.cp.feed
    out = []
    for e in feed_mod.read_feed(path, since_seq):
        out.append(e)
        if len(out) >= limit:
            break
    return FeedOut(entries=out, next_since_seq=out[-1].seq if out else since_seq)


def query_schema(user_id: str) -> dict[str, Any]:
    c = ctx(user_id)
    return {
        "version": qp.PLAN_VERSION,
        "how_to": ("Fill mentions with the things named in the question (type from entity_types when clear), ask "
                   "with what is being asked (relation from link_types if one fits; target_type for an unnamed "
                   "answer), and constraints: time = when the answer was TRUE or HAPPENED; message_time = only when "
                   "asking what was SAID/WRITTEN at a time. Dates are ISO and may be partial (2026-06). Use 'me' for "
                   "the user."),
        "json_schema": qp.QueryPlan.model_json_schema(by_alias=True),
        "entity_types": {n: d.get("attributes", {}) for n, d in c.schema.entity_types.items()},
        "link_types": {n: {"from": d["from"], "to": d["to"]} for n, d in c.schema.link_types.items()},
        "channels": qp.CHANNELS, "answer_shapes": qp.ANSWER_SHAPES, "statuses": qp.STATUSES,
        "examples": qp.EXAMPLES,
    }


class ExportOut(BaseModel):
    path: str
    size_bytes: int


def export(user_id: str) -> ExportOut:
    c = ctx(user_id)
    import os
    root = Path(os.environ.get("KB_EXPORTS_DIR") or config.get("storage", "exports_root", default="exports"))
    root = root if root.is_absolute() else Path(config.ROOT) / root
    out = root / user_id / f"{timeutil.now_utc().strftime('%Y%m%dT%H%M%S%fZ')}.bundle"
    p = git.bundle(c.kp.root, out)
    return ExportOut(path=str(p), size_bytes=p.stat().st_size)


def not_ready(what: str, phase: int, hint: str | None = None):
    raise KbError("not_ready", f"{what} is not available yet (Phase {phase})", hint)
