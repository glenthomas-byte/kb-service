"""Other services (plan 2.5): capture, feed_read, query_schema, export, and Phase 5/14 stubs."""
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from kb import config, contexts, timeutil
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
    tasks: list[LLMTask] = Field(default_factory=list)      # AI tasks for the caller to do now (triage)
    how_to: str | None = None
    notes: list[str] = Field(default_factory=list)          # e.g. not stored: a never-store rule matched (D-059)


def capture(user_id: str, text: str, channel: str = "chat", priority: Literal["high", "normal"] = "high",
            reference_time: str | None = None, context_ref: str | None = None, author: str | None = None,
            content_pointers: list[ContentPointer] | None = None, context: str | None = None) -> CaptureOut:
    """A note typed by the user: the ingest path, interactive (its AI tasks come back in the reply)."""
    from kb.ingest.raw import RawItem
    from kb.schema.models import Participant
    from kb.services.ingest import ingest
    if not text.strip():
        raise KbError("validation", "text is empty")
    item = RawItem(channel=channel, text=text, priority=priority, reference_time=reference_time,
                   context_ref=context_ref, author=Participant(name=author) if author else None,
                   content_pointers=content_pointers or [], context=context)
    r = ingest(user_id, [item], interactive=True)
    one = r.items[0]
    return CaptureOut(source_id=one.source_id, tier=one.tier, duplicate=one.duplicate, tasks=r.tasks, how_to=r.how_to,
                      notes=r.notes)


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
    """The question-breakdown contract (D-017) in this user's vocabulary: format, types, relations, synonyms,
    domains, worked examples. A client breaks a question down with it and calls retrieve (D-031)."""
    from kb.content.store import load_manifest
    c = ctx(user_id)
    domains = ["personal", "business", *load_manifest(c.cp).domains]
    return {
        "version": qp.PLAN_VERSION,
        "how_to": (
            "Break the question down, then call retrieve(plan) and answer from what it returns, citing ids; then "
            "record_answer. mentions: the things named in the question as written (type from entity_types when "
            "clear; 'me' for the user; role subject = what it is about, object = the other end asked about, context "
            "= a group/place/topic that narrows it). ask: what is asked in plain words; relation from link_types "
            "when one fits; attribute for a detail (e.g. allergy); target_type when the answer is an unnamed thing "
            "('which table…'). constraints.time = when the answer was TRUE or HAPPENED (a fact counts if it could "
            "have been true in the period); message_time = only when asking what was SAID or WRITTEN at a time; "
            "as_of = what was true and known on that date; status current / ended / any. Dates ISO, partial allowed "
            "(2026, 2026-06). expansions: other words for the key terms (kid → child, son, daughter) — they help "
            "the message search. constraints.context: one of contexts when the question is limited to it ('at "
            "Acme', 'personal only'), else null (every context)."),
        "json_schema": qp.QueryPlan.model_json_schema(by_alias=True),
        "entity_types": {n: d.get("attributes", {}) for n, d in c.schema.entity_types.items() if not d.get("reserved")},
        "link_types": {n: {"from": d["from"], "to": d["to"], "attributes": d.get("attributes", {})}
                       for n, d in c.schema.link_types.items()},
        "synonyms": c.schema.synonyms,
        "event_kinds": {n: d.get("description", "") for n, d in c.schema.event_kinds.items() if not d.get("reserved")},
        "domains": list(dict.fromkeys(domains)),
        "contexts": [{"id": x.id, "name": x.name, **({"from": str(x.from_)} if x.from_ else {}),
                      **({"to": str(x.to)} if x.to else {}), **({"archived": True} if x.archived else {})}
                     for x in contexts.load(c.kp).live()],
        "channels": qp.CHANNELS,
        "answer_shapes": qp.ANSWER_SHAPES, "statuses": qp.STATUSES,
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
