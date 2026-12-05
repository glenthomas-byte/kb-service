"""Record types (KB_IMPLEMENTATION_PLAN.md 1.1). Pydantic v2, extra fields forbidden.

Serialization: `dump(model)` → dict with None values dropped; files are written with sorted keys and 2-space indent
(kb.store.files.write_json).
"""
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Id = Annotated[str, Field(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
Timestamp = datetime
PartialDate = Annotated[str, Field(pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$")]
UserId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")]   # folder-safe user id


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=False, validate_assignment=False)

    @field_validator("*", mode="after")
    @classmethod
    def _tz_aware(cls, v):
        if isinstance(v, datetime) and v.tzinfo is None:
            raise ValueError("timestamps must be timezone-aware")
        return v


def dump(m: BaseModel) -> dict:
    return m.model_dump(mode="json", exclude_none=True)


# ---------------------------------------------------------------- 1.1.1 common
class Status(StrEnum):
    proposed = "proposed"
    confirmed = "confirmed"
    disputed = "disputed"
    retracted = "retracted"


class Provenance(Model):
    source_id: Id
    evidence: str | None = Field(None, max_length=300)
    prompt_version: str | None = None
    model: str | None = None
    executor: str | None = None               # D-022: client | server | sampling
    recorded_at: Timestamp
    recorded_by: Literal["extract", "user", "import", "correction", "job"]
    confidence: float = Field(1.0, ge=0, le=1)


# ---------------------------------------------------------------- 1.1.3 link
class Link(Model):
    id: Id
    from_id: Id
    from_type: str
    type: str
    to_id: Id
    to_type: str
    attributes: dict[str, Any] = {}
    valid_from: PartialDate | None = None
    valid_to: PartialDate | None = None
    ended_by: PartialDate | None = None       # ended at the latest by then, exact end unknown (D-033 item 3)
    recorded_at: Timestamp
    expired_at: Timestamp | None = None
    status: Status = Status.confirmed
    provenance: list[Provenance] = Field(min_length=1)
    provenance_dropped: int | None = None     # older sources trimmed from the middle (D-039 item 1)
    weight: float = 1.0


# ---------------------------------------------------------------- 1.1.4 event
class Event(Model):
    """Something that happened, is planned, or was cancelled (Phase 7, D-033). Kinds come from the schema
    (encounter, meeting, call, meal, trip, visit, celebration, appointment, email_exchange, other; run = system)."""
    id: Id
    kind: str = Field(min_length=1, max_length=40)
    occurred_on: PartialDate
    participants: list[Id]
    context_id: Id | None = None
    attributes: dict[str, Any] = {}
    provenance: Provenance
    title: str | None = Field(None, max_length=200)
    ends_on: PartialDate | None = None
    at: str | None = Field(None, pattern=r"^\d{2}:\d{2}$")           # time of day, when known
    status: Literal["happened", "planned", "cancelled", "withdrawn"] = "happened"   # withdrawn: undone, hidden
    place_id: Id | None = None
    series_id: Id | None = None               # the schedule this is an occurrence of


class Series(Model):
    """A recurring schedule (Phase 7, D-033 item 2): one record with a rule; dates are worked out when asked."""
    id: Id
    title: str = Field(min_length=1, max_length=200)
    kind: str = Field(min_length=1, max_length=40)
    rule: str                                 # kb.timeline.rules: "monthly: 2nd thu 19:00", "weekly: tue" …
    participants: list[Id] = []
    place_id: Id | None = None
    context_id: Id | None = None              # the group / organisation it belongs to (book club)
    valid_from: PartialDate | None = None
    valid_to: PartialDate | None = None       # ended (e.g. replaced by a new schedule)
    status: Literal["active", "withdrawn"] = "active"
    replaced_by: Id | None = None
    provenance: list[Provenance] = []
    created_at: Timestamp


class ProposedSeries(Model):
    title: str
    kind: str = "other"
    rule: str
    participants: list[str] = []
    place_ref: str | None = None
    context_ref: str | None = None
    valid_from: PartialDate | None = None
    when_text: str | None = None
    evidence: str
    replaces: Id | None = None


class EncounterSummary(Model):
    with_id: Id
    context_id: Id | None = None
    year: int
    count: int
    first: PartialDate
    last: PartialDate
    source_ids: list[Id] = Field(default_factory=list, max_length=50)


# ---------------------------------------------------------------- 1.1.2 entity
class Entity(Model):
    id: Id
    type: str
    name: str = Field(min_length=1)
    aliases: list[str] = []
    attributes: dict[str, Any] = {}
    free_attributes: dict[str, Any] = {}
    summary: str = ""
    links: list[Link] = []
    links_external: bool = False
    link_counts: dict[str, int] = {}
    encounter_summary: list[EncounterSummary] = []
    tombstone: bool = False
    merged_into: Id | None = None
    context: str | None = None                # the context it first appeared in (D-044); none → the default
    schema_version: str
    created_at: Timestamp
    updated_at: Timestamp
    provenance: list[Provenance] = []
    provenance_dropped: int | None = None     # older sources trimmed from the middle (D-039 item 1)
    claims: dict[str, list["AttributeClaim"]] | None = None   # D-030: new values waiting beside the current one

    @model_validator(mode="after")
    def _merged_needs_tombstone(self):
        if self.merged_into is not None and not self.tombstone:
            raise ValueError("merged_into may only be set when tombstone is true")
        if self.merged_into == self.id:
            raise ValueError("an entity cannot be merged into itself")
        return self


class AttributeClaim(Model):
    """A different value for an attribute, stored beside the current one until confirmed (D-030 item 5)."""
    value: Any
    source_id: Id
    evidence: str | None = Field(None, max_length=300)
    confidence: float = Field(1.0, ge=0, le=1)
    recorded_at: Timestamp
    proposal_id: Id | None = None


# ---------------------------------------------------------------- 1.1.5 source (lives in content/, D-019)
class ContentPointer(Model):
    kind: Literal["code", "document", "image", "sql", "attachment"]
    uri: str
    hash: str
    excerpt: str | None = Field(None, max_length=500)


class Classification(Model):
    relevant: bool
    kind: Literal["fact", "rule", "sql", "process", "schedule", "noise"]
    domain: str
    mentions: list[Id] = []
    priority: Literal["high", "normal", "low"]
    prompt_version: str
    model: str
    executor: str | None = None

    @field_validator("domain")
    @classmethod
    def _norm_domain(cls, v: str) -> str:
        return v.strip().lower()[:40]


class Participant(Model):
    """A person on a message (sender, recipient, attendee, thread member). At least one field is set."""
    name: str | None = None
    email: str | None = None
    handle: str | None = None                 # e.g. @dana on Slack

    @model_validator(mode="after")
    def _one(self):
        if not (self.name or self.email or self.handle):
            raise ValueError("a participant needs a name, email or handle")
        return self


class SourceMention(Model):
    """A known entity involved in a source, and how we know (D-020)."""
    entity_id: Id
    how: Literal["participant", "author", "text", "triage", "extracted"]


class Source(Model):
    id: Id
    tier: Literal["inbox", "staged", "archive"]
    channel: str
    priority: Literal["high", "normal", "low"] = "normal"
    received_at: Timestamp
    reference_time: PartialDate | None = None
    context_ref: str | None = None
    author: Participant | None = None         # who sent / wrote it
    author_weight: float = 1.0
    participants: list[Participant] = []      # people on the message (headers, attendees, thread members)
    external_id: str | None = None            # id in the origin system (Slack ts, email Message-ID) for dedupe
    context: str | None = None                # filed under this context by a routing rule or the owner (D-056);
                                              # none: the account's context decides
    account: str | None = None                # "<channel>:<account>" it came through, or "context:<id>"; its
                                              # context is looked up from this (D-044), none → the default
    ingested_at: Timestamp | None = None      # when it reached the inbox (received_at can be years earlier)
    mentions: list[SourceMention] = []        # known entities involved; truth for the mentions index (D-020)
    text: str
    content_pointers: list[ContentPointer] = []
    hash: str
    classification: Classification | None = None
    extraction_ids: list[Id] = []
    disputed: bool = False
    noise: bool = False
    manifest_path: str = ""                   # path relative to content/, set by the content store
    chunks: list["Chunk"] = []                # passages (D-016), set when archived
    secrets_removed: list[str] = []           # D-058: kinds of secret code removed before saving (never the secret)
    removed_at: Timestamp | None = None       # removed by the owner (Phase 13): out of every index; kept 14 days for
                                              # undo under content/removed/, then cut to id + hash (not imported again)


class Chunk(Model):
    chunk_id: str                             # "<source_id>:<n>"
    text: str
    node_ids: list[Id] = []


class ChunkRow(Model):
    chunk_id: str
    source_id: Id
    year: int
    text: str
    node_ids: list[Id] = []


# ---------------------------------------------------------------- 1.1.6 proposal
class Resolution(Model):
    decision: Literal["match", "merge_candidate", "new"]
    matched_id: Id | None = None
    candidates: list[tuple[Id, float]] = []
    verdict_confidence: float | None = None
    verdict_reason: str | None = None
    suspected_same_as: list[Id] = []          # Phase 4.5: stored as new + a suspected identity link to each
    not_same_as: list[Id] = []                # judged different: recorded so the pair is not asked again


class ProposedEntity(Model):
    ref: str
    type: str
    name: str
    aliases: list[str] = []
    attributes: dict[str, Any] = {}
    resolution: Resolution
    attribute_evidence: dict[str, str] = {}    # detail → the quote that states it
    claim_attributes: list[str] = []           # details without a verifiable quote: stored as claims (Phase 4.4)
    context: str | None = None                 # a new entry's context, if not the message's (contacts, D-044 2)
    same_as_ref: str | None = None             # the same person as this ref, in another context: linked, not merged


class ProposedLink(Model):
    from_ref: str
    type: str
    to_ref: str
    attributes: dict[str, Any] = {}
    valid_from: PartialDate | None = None
    valid_to: PartialDate | None = None
    evidence: str
    confidence: float = Field(ge=0, le=1)
    when_text: str | None = None              # the words that gave the date ("next Monday"), resolved by code
    claim: bool = False                       # D-030 item 4: stored as an unconfirmed claim (status proposed)
    ended_unknown: bool = False               # over, end not given → ended_by = the reference date (D-033)
    ended_by: PartialDate | None = None
    hold: str | None = None                   # why it must wait for the owner (e.g. new_link_type), Phase 4.6


class ProposedEvent(Model):
    """An event whose participants may still be proposal refs (n1, n2 …). Phase 7: any kind, planned / cancelled."""
    kind: str = "encounter"
    occurred_on: PartialDate
    when_text: str | None = None
    participants: list[str]
    context_ref: str | None = None
    title: str | None = None
    status: Literal["happened", "planned", "cancelled"] = "happened"
    ends_on: PartialDate | None = None
    at: str | None = None
    place_ref: str | None = None
    suggested_kind: str | None = None         # an unknown kind, kept as "other" until approved


class CheckNote(Model):
    """What code changed or dropped in a proposal, and why (Phase 4.4)."""
    item: str                                 # e.g. "link 2", "entity n1", "invalidation 0"
    rule: str                                 # e.g. "evidence_not_in_message"
    action: Literal["dropped", "fixed", "held", "claim", "noted"]
    detail: str = ""


class Invalidation(Model):
    link_id: Id
    action: Literal["close", "retract"]
    at: PartialDate | Timestamp
    reason: str


class Proposal(Model):
    id: Id
    kind: Literal["extraction", "correction", "merge", "split", "schema", "import", "claim", "never_store"]
    origin: Literal["message", "answer", "user", "import", "job"] = "message"   # D-021: learned from a question = answer
    source_ids: list[Id]
    entities: list[ProposedEntity] = []
    links: list[ProposedLink] = []
    invalidations: list[Invalidation] = []
    events: list[Event] = []
    proposed_events: list[ProposedEvent] = []
    proposed_series: list["ProposedSeries"] = []
    flags: list[str] = []
    notes: list[CheckNote] = []               # Phase 4.4: what the code checks changed
    parent_id: Id | None = None               # a held item split from this extraction (D-015, Phase 4.6)
    extra_ops: list[dict[str, Any]] = []      # corrections (Phase 6): remove_detail, confirm_claim
    target: dict[str, Any] | None = None      # merge: {keep_id, drop_id}; claim: {node_id, link_id | attribute, value};
                                              # held until a schema proposal is confirmed: {after_schema}
    confidence: float = Field(1.0, ge=0, le=1)
    auto_confirmable: bool = False
    status: Literal["open", "confirmed", "rejected", "superseded", "auto_applied", "undone"] = "open"
    created_at: Timestamp
    decided_at: Timestamp | None = None
    decided_by: str | None = None
    edits: dict[str, Any] | None = None
    schema_change: dict[str, Any] | None = None       # kind=schema: the type/link-type definition proposed
    prompt_version: str | None = None
    model: str | None = None
    executor: str | None = None
    outcome: dict[str, Any] | None = None             # result of confirm, returned again on repeat (idempotent)


# ---------------------------------------------------------------- 1.1.7
class Answer(Model):
    id: Id
    question: str
    decomposition: dict[str, Any] = {}
    path: Literal["structured", "fuzzy", "hot_only", "retrieve", "ask", "ask_structured"] = "structured"
    node_ids: list[Id] = []
    link_ids: list[Id] = []
    chunk_ids: list[str] = []
    source_ids: list[Id] = []
    unprocessed_source_ids: list[Id] = []
    text: str
    created_at: Timestamp
    prompt_versions: dict[str, str] = {}
    search_messages: bool = True
    event_ids: list[Id] = []
    cited: list[str] = []                     # every id the answer cited (facts, encounters, passages)
    confidence: float | None = None
    caveats: list[str] = []                   # added by code: unconfirmed claims, unprocessed messages, duplicates
    needs_clarification: str | None = None
    material_id: str | None = None
    wide: bool = False
    executor: str | None = None
    model: str | None = None
    learn_task_ids: list[str] = []
    trace_ids: list[str] = []                 # the requests that gathered the material and recorded it (Phase 11)


class TestCase(Model):
    __test__ = False  # not a pytest class
    id: Id
    kind: Literal["extraction", "correction", "retrieval"]
    source_ids: list[Id]
    expected: dict[str, Any]
    created_from: Id
    schema_version: str
    prompt_version: str
    created_at: Timestamp
    domain: str | None = None                 # personal | business (Phase 9, D-014)
    checks: dict[str, Any] = {}               # what must now hold, in names (quality set form, plan 9.5)


class IdentityLink(Model):
    id: Id
    a_id: Id
    b_id: Id
    relation: Literal["same_as", "not_same_as"]
    confidence: float = Field(ge=0, le=1)
    status: Literal["suspected", "confirmed", "rejected"]
    reason: str
    created_at: Timestamp
    decided_at: Timestamp | None = None


class JobRecord(Model):
    name: str
    started_at: Timestamp
    ended_at: Timestamp | None = None
    outcome: Literal["ok", "failed", "partial"]
    detail: str | None = None


class KnowledgeManifest(Model):
    """knowledge/manifest.json. (derived) fields are overwritten by rebuild; all others are truth.
    The current git sha is not stored here (it would leave the tree permanently modified): use kb.store.git.head."""
    user_id: UserId
    created_at: Timestamp
    schema_version: str
    embedding_model: str
    embedding_dimensions: int
    counts: dict[str, int] = {}               # (derived) entities per type, "links", "events", "runs"
    closed_months: list[str] = []
    sharded_types: list[str] = []
    split_name_buckets: list[str] = []
    derived_dirty: bool = False
    jobs: list[JobRecord] = []                # last 100


class ContentManifest(Model):
    """content/manifest.json (D-019)."""
    user_id: UserId
    created_at: Timestamp
    embedding_model: str
    embedding_dimensions: int
    tiers: dict[str, int] = {}                # (derived) source count per tier
    cursors: dict[str, str] = {}              # "slack:<channel_id>" → last ts; truth
    derived_dirty: bool = False
    last_sweep: Timestamp | None = None
    domains: list[str] = []                   # (derived) domains triage has used, offered to the next triage
    jobs: list[JobRecord] = []


Source.model_rebuild()
Entity.model_rebuild()
Proposal.model_rebuild()
