"""Original messages (plan 3.5, 3.9): search_messages, get_source, ingest_status. No AI.

search_messages: (optional) entity → its messages via the mentions index (D-020); keyword hits from the word index
and meaning hits from the passage vectors, both inside the same filters → reciprocal rank fusion (k = 60).
The word index doubles as the filter for meaning hits (dates, channel, domain, tier live there), so both lists obey
the same filters without reading any message file."""
import re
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


# ---------------------------------------------------------------- list_messages (web browsing)
BROWSE_MAX = 100_000               # passages read to group messages by channel and month


class MessageRow(BaseModel):
    id: str
    channel: str
    place: str | None = None                                  # where inside the channel: a Slack channel's name
    tier: str
    received_at: datetime | None = None
    snippet: str = ""


STAGES = {"waiting": ("inbox", "staged"), "processed": ("archive",)}   # waiting: new, or sorted with facts not taken yet
NOISE_GLOB = "*/*/noise/*.json.zst"                           # archive/<YYYY>/<MM>/noise/: sorted as noise


class MessagesListOut(BaseModel):
    stages: dict[str, int] = Field(default_factory=dict)      # waiting / processed / noise → messages
    channels: dict[str, int] = Field(default_factory=dict)    # messages per channel (inside `stage` when given)
    places: dict[str, int] = Field(default_factory=dict)      # Slack channel name → threads, inside `channel`
    months: dict[str, int] = Field(default_factory=dict)      # YYYY-MM → messages, inside `channel` / `place`
    messages: list[MessageRow] = Field(default_factory=list)  # with channel and month: that month's, newest first
    total: int = 0                                            # messages in `messages`' selection before paging
    next_offset: int | None = None


_SLACK_HEAD = re.compile(r"^\[#([^\]]+)\] thread started")
_SLACK_SRC = re.compile(r"^source: slack (\S+) /", re.M)


def _place(channel: str, text: str) -> str | None:
    """A Slack thread's channel name, from the heading its stored text starts with (or the channel id)."""
    if channel != "slack":
        return None
    m = _SLACK_HEAD.match(text)
    if m:
        return "#" + m.group(1)
    m = _SLACK_SRC.search(text)
    return m.group(1) if m else None


def _browse_snippet(text: str) -> str:
    lines = [x for x in text.splitlines() if x.strip()]
    if len(lines) > 1 and lines[0].startswith("["):         # a heading such as "[#channel] thread started …"
        lines = lines[1:]
    text = re.sub(r"^source: \S+ \S+ / \S+\s+", "", " ".join(" ".join(lines).split()))   # Slack's pointer line
    return text[:160]


def list_messages(user_id: str, channel: str | None = None, month: str | None = None, limit: int = 100,
                  offset: int = 0, stage: str | None = None, place: str | None = None,
                  context: str | None = None) -> MessagesListOut:
    """Messages grouped for browsing: counts per stage (waiting to be processed / processed), per channel, per Slack
    channel name (`places`) and per month; messages when a `place` or a `month` is given, newest first.
    Read from the word index (no message file is opened); messages sorted as noise are not in it."""
    c = ctx(user_id)
    cp = c.cp
    try:
        scope = contexts.Scope(c.kp, None if context in (None, "all") else context)
    except ValueError as e:
        raise KbError("validation", str(e), "ids are in contexts") from None
    if stage == "noise":
        return _list_noise(cp, month, limit, offset, scope)
    words = content_store.text_index(cp)
    rows: dict[str, MessageRow] = {}
    names_by_id: dict[str, str] = {}                          # Slack channel id → "#name"
    for h in words.search(None, limit=BROWSE_MAX, **scope.filters()):      # newest first, in the context(s) shown
        r = rows.get(h.source_id)
        if r is None:
            r = rows[h.source_id] = MessageRow(id=h.source_id, channel=h.channel, tier=h.tier,
                                               received_at=h.received_at, snippet=_browse_snippet(h.text))
        if r.place is None or h.chunk_id.endswith(":0"):      # the first passage carries the thread's heading
            r.place = _place(h.channel, h.text) or r.place
            head, src = _SLACK_HEAD.match(h.text), _SLACK_SRC.search(h.text)
            if head and src:
                names_by_id[src.group(1)] = "#" + head.group(1)
        if h.chunk_id.endswith(":0"):
            r.snippet = _browse_snippet(h.text)
    for r in rows.values():                                   # a thread stored without the heading: the id's name
        if r.place in names_by_id:
            r.place = names_by_id[r.place]
    out = MessagesListOut()
    for name, tiers in STAGES.items():
        out.stages[name] = sum(r.tier in tiers for r in rows.values())
    out.stages["noise"] = _list_noise(cp, None, 0, 0, scope).stages["noise"]
    staged = [r for r in rows.values() if not stage or r.tier in STAGES[stage]]
    for r in staged:
        out.channels[r.channel] = out.channels.get(r.channel, 0) + 1
    picked = [r for r in staged if not channel or r.channel == channel]
    if channel:
        for r in picked:
            if r.place:
                out.places[r.place] = out.places.get(r.place, 0) + 1
        out.places = dict(sorted(out.places.items(), key=lambda kv: (-kv[1], kv[0])))
    if place:
        picked = [r for r in picked if r.place == place]
    for r in picked:
        m = r.received_at.strftime("%Y-%m") if r.received_at else "unknown"
        out.months[m] = out.months.get(m, 0) + 1
    out.months = dict(sorted(out.months.items(), reverse=True))
    if month or place:
        if month:
            picked = [r for r in picked if (r.received_at.strftime("%Y-%m") if r.received_at else "unknown") == month]
        out.total = len(picked)
        out.messages = picked[offset:offset + limit]
        out.next_offset = offset + limit if offset + limit < len(picked) else None
    return out


def _list_noise(cp, month: str | None, limit: int, offset: int, scope=None) -> MessagesListOut:
    """Noise is not in the word index: months come from the archive folders, a month's messages from their files
    (read only when the view is narrowed to a context, to know where each came from)."""
    paths = sorted(cp.archive.glob(NOISE_GLOB), reverse=True) if cp.archive.exists() else []
    if scope is not None and scope.narrows:
        paths = [p for p in paths if scope.source_ok((s_ := src_mod.read_file(p)).account, s_.context)]
    out = MessagesListOut(stages={"noise": len(paths)})
    for p in paths:
        m = f"{p.parent.parent.parent.name}-{p.parent.parent.name}"
        out.months[m] = out.months.get(m, 0) + 1
    out.channels = {"noise": len(paths)} if paths else {}
    if month:
        rows = [src_mod.read_file(p) for p in paths if f"{p.parent.parent.parent.name}-{p.parent.parent.name}" == month]
        rows.sort(key=lambda s: (timeutil.to_utc(s.received_at), s.id), reverse=True)
        out.total = len(rows)
        out.messages = [MessageRow(id=s.id, channel=s.channel, tier=s.tier, received_at=s.received_at,
                                   snippet=_browse_snippet(s.text)) for s in rows[offset:offset + limit]]
        out.next_offset = offset + limit if offset + limit < len(rows) else None
    return out


# ---------------------------------------------------------------- not_noise (the owner corrects the sorting)
class NotNoiseOut(BaseModel):
    id: str
    tier: str
    tasks: list[str] = Field(default_factory=list)            # the fact-finding task(s) now waiting for the AI app
    note: str = ""


def not_noise(user_id: str, id: str, reason: str | None = None) -> NotNoiseOut:
    """The owner says a message sorted as noise is worth remembering: it moves to sorted (staged), enters search,
    and a fact-finding task waits for the AI app — the path a kept message takes after sorting."""
    from kb.content.store import ContentCommitSet, commit_content
    from kb.extract import extract
    from kb.schema.models import Classification
    c = ctx(user_id)
    try:
        s = src_mod.load(c.cp, id)
    except KeyError:
        raise not_found(f"message {id}") from None
    if not s.noise:
        raise KbError("conflict", "this message is not sorted as noise", "only noise messages can be changed this way")
    old = s.classification
    cl = Classification(relevant=True, kind="fact" if not old or old.kind == "noise" else old.kind,
                        domain=old.domain if old else "personal", mentions=old.mentions if old else [],
                        priority=old.priority if old else "normal", prompt_version="owner", model="owner",
                        executor="owner")
    kept = s.model_copy(update={"noise": False, "tier": "staged", "classification": cl})
    with trace.step("content", "the owner says this message is not noise", source_id=id, reason=reason) as st:
        commit_content(ContentCommitSet(user_id=user_id, reason=f"owner: not noise{f' ({reason})' if reason else ''}",
                                        by="user", sources_put=[kept]), embedder=embedder())
        tasks = extract.create_tasks(user_id, [src_mod.load(c.cp, id)])
        st["summary"] = f"moved to sorted; {len(tasks)} fact-finding task(s) waiting"
    return NotNoiseOut(id=id, tier="staged", tasks=[t.id for t in tasks],
                       note="Its facts will be found by your AI app with the other waiting work.")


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
    account: str | None = None                                # the account it came through (e.g. slack:acme.slack.com)
    secrets_removed: list[str] = Field(default_factory=list)  # D-058: kinds removed before saving (never the secret)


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
        raise not_found(f"message {id}", "ask_memory's passages carry message ids") from None
    from kb import contexts
    if not contexts.source_reached(contexts.load(c.kp), s.account, s.context):    # outside an app's contexts
        raise not_found(f"message {id}", "ask_memory's passages carry message ids")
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
                     thread=src_mod.thread(c.cp, s.channel, s.context_ref), extraction_ids=s.extraction_ids,
                     account=s.account, secrets_removed=s.secrets_removed)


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
