"""Original messages (plan 3.5, 3.9): search_messages, get_source, ingest_status. No AI.

search_messages: (optional) entity → its messages via the mentions index (D-020); keyword hits from the word index
and meaning hits from the passage vectors, both inside the same filters → reciprocal rank fusion (k = 60).
The word index doubles as the filter for meaning hits (dates, channel, domain, tier live there), so both lists obey
the same filters without reading any message file."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from kb import contexts, timeutil, trace
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content.text_index import TextHit
from kb.schema.models import Classification, Participant
from kb.services.context import ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import names, nodes
from kb.tasks import queue

RRF_K = 60
CANDIDATES = 50                    # hits taken from each list before fusing
ENTITY_SOURCES_MAX = 5_000         # most recent messages of an entity considered
Tier = Literal["inbox", "staged", "archive"]


# ---------------------------------------------------------------- search_messages
class EntityUsed(BaseModel):
    id: str
    type: str
    name: str
    messages: int                  # messages involving it, after date / channel filters


class MessageHit(BaseModel):
    source_id: str
    chunk_id: str
    snippet: str                   # matching words in <b>…</b> for word hits
    channel: str
    received_at: datetime | None
    tier: str
    domain: str = ""
    score: float
    how_matched: list[Literal["words", "meaning", "entity"]]


class SearchMessagesOut(BaseModel):
    results: list[MessageHit] = Field(default_factory=list)
    entities: list[EntityUsed] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def _resolve_entity(c, entity: str) -> list:
    """An id, or a name / nickname (exact matches in the name index; every match if several)."""
    try:
        e = nodes.load_node(c.kp, entity)
        return [] if e.tombstone else [e]
    except (nodes.NodeNotFound, ValueError):
        pass
    out = []
    for h in names.lookup(c.kp, entity, split=c.split):
        try:
            e = nodes.load_node(c.kp, h.id)
        except nodes.NodeNotFound:
            continue
        if not e.tombstone and e.id not in {x.id for x in out}:
            out.append(e)
    return out


def _years(since: datetime | None, until: datetime | None) -> list[int] | None:
    if not since and not until:
        return None
    lo = since.year if since else 1970
    hi = until.year if until else timeutil.now_utc().year + 1
    return list(range(lo, hi + 1))


def search_messages(user_id: str, query: str | None = None, entity: str | None = None,
                    since: datetime | None = None, until: datetime | None = None, channels: list[str] | None = None,
                    domain: str | None = None, tiers: list[Tier] | None = None, limit: int = 10,
                    context: str | None = None, include_archived: bool = False) -> SearchMessagesOut:
    c = ctx(user_id)
    query = (query or "").strip() or None
    if not query and not entity:
        raise KbError("validation", "give a query, an entity, or both")
    for d in (since, until):
        if d is not None and d.tzinfo is None:
            raise KbError("validation", "since / until must include a timezone, e.g. 2026-06-01T00:00:00Z")
    out = SearchMessagesOut()
    try:
        scope = contexts.Scope(c.kp, context, include_archived, c.split)
    except ValueError as e:
        raise KbError("validation", str(e), "list them with contexts") from None
    filters = dict(since=since, until=until, channels=channels, domain=domain.strip().lower() if domain else None,
                   tiers=tiers, **scope.filters())
    words = content_store.text_index(c.cp)

    source_ids = None
    if entity:
        with trace.step("mentions", "messages involving the entity", entity=entity) as st:
            ents = _resolve_entity(c, entity)
            source_ids = []
            for e in ents:
                rows = mentions_mod.sources(c.cp, e.id, since, until, channels, limit=ENTITY_SOURCES_MAX)
                out.entities.append(EntityUsed(id=e.id, type=e.type, name=e.name, messages=len(rows)))
                source_ids += [r["source_id"] for r in rows if r["source_id"] not in source_ids]
            if not ents:
                out.notes.append(f"no entry called {entity!r}; use find to look it up")
            elif len(ents) > 1:
                out.notes.append(f"{entity!r} matches {len(ents)} entries; messages of all of them are included")
            if any(x.messages >= ENTITY_SOURCES_MAX for x in out.entities):
                out.notes.append(f"only the {ENTITY_SOURCES_MAX} most recent messages per entry were searched")
            st["output"] = [x.model_dump() for x in out.entities]
            st["summary"] = f"{len(source_ids)} messages from {len(ents)} entr{'y' if len(ents) == 1 else 'ies'}"
        if not source_ids:
            return out

    if not query:                     # an entity's messages, newest first
        with trace.step("word_index", "list the entity's messages, newest first") as st:
            hits = words.search(None, source_ids=source_ids, limit=limit * 5, **filters)
            seen, results = set(), []
            for h in hits:
                if h.source_id not in seen:
                    seen.add(h.source_id)
                    results.append(_hit(h, 0.0, ["entity"]))
            out.results = results[:limit]
            st["summary"] = f"{len(out.results)} messages"
        return out

    with trace.step("word_index", "keyword search", query=query, **{k: v for k, v in filters.items() if v}) as st:
        word_hits = words.search(query, source_ids=source_ids, limit=CANDIDATES, **filters)
        st["output"] = [{"chunk_id": h.chunk_id, "score": h.score} for h in word_hits[:20]]
        st["summary"] = f"{len(word_hits)} passages"

    with trace.step("message_vectors", "meaning search over passages", query=query) as st:
        emb = embedder()
        vec = content_store.vectors(c.cp, emb)
        raw = vec.search_chunks(emb.embed([query])[0], k=CANDIDATES * 2, years=_years(since, until),
                                source_ids=source_ids)
        # keep only passages that pass the same filters (one word-index lookup by chunk id)
        allowed = {h.chunk_id: h for h in words.search(None, chunk_ids=[r["chunk_id"] for r in raw],
                                                       source_ids=source_ids, limit=len(raw) or 1, **filters)}
        meaning = [(r, allowed[r["chunk_id"]]) for r in raw if r["chunk_id"] in allowed][:CANDIDATES]
        st["output"] = [{"chunk_id": r["chunk_id"], "similarity": round(r["score"], 3)} for r, _ in meaning[:20]]
        st["summary"] = f"{len(meaning)} of {len(raw)} passages pass the filters"

    with trace.step("pipeline", "combine keyword and meaning results (reciprocal rank fusion)", k=RRF_K) as st:
        fused: dict[str, dict] = {}
        for rank, h in enumerate(word_hits):
            f = fused.setdefault(h.chunk_id, {"hit": h, "score": 0.0, "how": []})
            f["score"] += 1 / (RRF_K + rank + 1)
            f["how"].append("words")
        for rank, (_r, h) in enumerate(meaning):
            f = fused.setdefault(h.chunk_id, {"hit": h, "score": 0.0, "how": []})
            f["score"] += 1 / (RRF_K + rank + 1)
            f["how"].append("meaning")
        ranked = sorted(fused.values(), key=lambda f: (-f["score"], f["hit"].chunk_id))
        how_extra = ["entity"] if entity else []
        out.results = [_hit(f["hit"], f["score"], f["how"] + how_extra) for f in ranked[:limit]]
        st["output"] = [{"chunk_id": r.chunk_id, "score": r.score, "how": r.how_matched} for r in out.results]
        st["summary"] = f"{len(out.results)} results ({sum('words' in r.how_matched and 'meaning' in r.how_matched for r in out.results)} found both ways)"
    return out


def _hit(h: TextHit, score: float, how: list[str]) -> MessageHit:
    return MessageHit(source_id=h.source_id, chunk_id=h.chunk_id, snippet=h.snippet, channel=h.channel,
                      received_at=h.received_at, tier=h.tier, domain=h.domain, score=round(score, 5),
                      how_matched=how)


# ---------------------------------------------------------------- get_source
class MentionOut(BaseModel):
    entity_id: str
    how: str
    name: str | None = None        # None when the entry no longer exists
    type: str | None = None


class SourceOut(BaseModel):
    id: str
    tier: str
    channel: str
    priority: str
    received_at: datetime
    ingested_at: datetime | None = None
    reference_time: str | None = None
    context_ref: str | None = None
    external_id: str | None = None
    author: Participant | None = None
    participants: list[Participant] = Field(default_factory=list)
    text: str
    classification: Classification | None = None
    noise: bool = False
    disputed: bool = False
    mentions: list[MentionOut] = Field(default_factory=list)
    thread: list[str] = Field(default_factory=list)           # ids of the messages in the same thread, in order
    extraction_ids: list[str] = Field(default_factory=list)


def _removal(c, source_id: str):
    """The proposal that removed this message, if it was removed (and the text is still kept for undo)."""
    from kb.content import sources as src_mod
    try:
        s = src_mod.load(c.cp, source_id, include_removed=True)
    except KeyError:
        return None
    if s.removed_at is None or not s.text:
        return None
    from kb.services.review import _all_proposals
    return next((p for p in reversed(_all_proposals(c)) if "removed_message" in p.flags and p.status == "confirmed"
                 and (p.target or {}).get("source_id") == source_id), None)


def get_source(user_id: str, id: str) -> SourceOut:
    c = ctx(user_id)
    try:
        s = src_mod.load(c.cp, id)
    except KeyError:
        gone = _removal(c, id)
        if gone:                                    # removed by the owner (Phase 13): say so, and how to undo
            raise KbError("not_found", f"this message was removed on {gone.created_at:%Y-%m-%d}",
                          f"undo_proposal {gone.id} brings it back") from None
        raise not_found(f"message {id}", "search_messages returns message ids") from None
    ms = []
    for m in s.mentions:
        try:
            e = nodes.load_node(c.kp, m.entity_id)
            ms.append(MentionOut(entity_id=e.id, how=m.how, name=e.name, type=e.type))
        except nodes.NodeNotFound:
            ms.append(MentionOut(entity_id=m.entity_id, how=m.how))
    return SourceOut(id=s.id, tier=s.tier, channel=s.channel, priority=s.priority, received_at=s.received_at,
                     ingested_at=s.ingested_at, reference_time=s.reference_time, context_ref=s.context_ref,
                     external_id=s.external_id, author=s.author, participants=s.participants, text=s.text,
                     classification=s.classification, noise=s.noise, disputed=s.disputed, mentions=ms,
                     thread=src_mod.thread(c.cp, s.channel, s.context_ref), extraction_ids=s.extraction_ids)


# ---------------------------------------------------------------- ingest_status
class IngestStatusOut(BaseModel):
    tiers: dict[str, int]                                      # messages per tier
    triage_tasks: dict[str, int] = Field(default_factory=dict)  # waiting / claimed
    extract_tasks: dict[str, int] = Field(default_factory=dict)
    dedupe_tasks: dict[str, int] = Field(default_factory=dict)
    oldest_inbox_minutes: float | None = None
    oldest_staged_minutes: float | None = None
    untriaged_policy: str
    domains: list[str] = Field(default_factory=list)
    cursors: dict[str, str] = Field(default_factory=dict)       # connector positions, knowledge feed
    last_sweep: datetime | None = None
    needs_rebuild: bool = False                                 # a derived index update failed earlier


def _oldest_minutes(folder, now) -> float | None:
    oldest = None
    for p in folder.glob("*.json"):                            # inbox / staged are the small, short-lived tiers
        s = src_mod.read_file(p)
        t = s.ingested_at or s.received_at
        oldest = t if oldest is None or t < oldest else oldest
    return round((now - oldest).total_seconds() / 60, 1) if oldest else None


def ingest_status(user_id: str) -> IngestStatusOut:
    from kb import config
    c = ctx(user_id)
    m = content_store.load_manifest(c.cp)
    now = timeutil.now_utc()
    q = queue.summary(user_id)
    return IngestStatusOut(tiers=m.tiers, triage_tasks=q.get("triage", {}), extract_tasks=q.get("extract", {}),
                           dedupe_tasks=q.get("dedupe", {}),
                           oldest_inbox_minutes=_oldest_minutes(c.cp.inbox, now),
                           oldest_staged_minutes=_oldest_minutes(c.cp.staged, now),
                           untriaged_policy=config.get("tiers", "untriaged_policy", default="wait"),
                           domains=m.domains, cursors=m.cursors, last_sweep=m.last_sweep,
                           needs_rebuild=m.derived_dirty)
