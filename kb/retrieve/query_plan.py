"""The question breakdown (QueryPlan, D-017; carried over from the prototype): who/what a question is about, what is asked, and its constraints.

Produced by the server (decompose, small LLM) or supplied by a client from its own LLM. Either way it is
validated here: unknown types/relations are dropped with a warning (never a hard error), dates normalised,
limits capped. Retrieval (retrieve.py) runs only from a validated plan.
"""
import calendar
import re
from datetime import date

from pydantic import BaseModel, Field

from kb.schema import registry

_BASE = registry.load_base()
ENTITY_TYPES = list(_BASE.entity_types)
LINK_TYPES = list(_BASE.link_types)

PLAN_VERSION = "0.1"
CHANNELS = ["chat", "slack", "email", "zoom", "calendar", "voice", "api"]
ANSWER_SHAPES = ["value", "list", "count", "timeline", "summary", "yes_no"]
STATUSES = ["current", "ended", "any"]
ROLES = ["subject", "object", "context"]
MAX_MENTIONS = 8
MAX_EXPANSIONS = 10
ME_WORDS = {"me", "i", "my", "myself", "mine"}


# ---------------------------------------------------------------- client-facing model (lenient: defaults everywhere)
class Mention(BaseModel):
    text: str = Field(description="the name or phrase as written, e.g. 'Dev', 'reward_metadata_v1', 'me'")
    type: str | None = Field(None, description="entity type from query_schema, e.g. person, table; null if unsure")
    role: str = Field("subject", description="subject (what the question is about) | object | context")


class Ask(BaseModel):
    what: str = Field("", description="what is being asked, in plain words, e.g. 'his employer'")
    relation: str | None = Field(None, description="link type from query_schema that answers it, e.g. works_at")
    attribute: str | None = Field(None, description="attribute name if the answer is an attribute, e.g. allergy")
    target_type: str | None = Field(None, description="entity type of the answer when the answer is a thing that is "
                                    "not named in the question, e.g. table for 'which table…'; else null")


class Window(BaseModel):
    start: str | None = Field(None, alias="from", description="ISO date, partial allowed: 2026, 2026-06, 2026-06-03")
    end: str | None = Field(None, alias="to", description="ISO date, partial allowed")
    model_config = {"populate_by_name": True}


class Constraints(BaseModel):
    time: Window | None = Field(None, description="period the facts/events must cover (when it was TRUE / HAPPENED)")
    message_time: Window | None = Field(None, description="only messages RECEIVED in this period ('in last Tuesday's call')")
    as_of: str | None = Field(None, description="answer as things stood on this date (default today)")
    status: str = Field("any", description="current | ended | any")
    sources: list[str] = Field(default_factory=list, description="only these channels, e.g. ['slack', 'email']; "
                               "empty = all")
    domain: str | None = Field(None, description="personal, business, or a domain from query_schema; null = any")
    event_kinds: list[str] = Field(default_factory=list, description="only these kinds of event (meal, call, "
                                   "meeting …, see query_schema event_kinds); empty = all")
    context: str | None = Field(None, description="only this context, an id from query_schema contexts, when the "
                                "owner plainly limits the question ('at work at Acme' → acme, 'personal only' → "
                                "personal); 'all' when they ask for everything; null = as the conversation goes "
                                "(context_memory) — a company named as a topic is a mention, not a context")


class QueryPlan(BaseModel):
    question: str = Field(description="the original question text")
    mentions: list[Mention] = Field(default_factory=list)
    ask: Ask = Field(default_factory=Ask)
    constraints: Constraints = Field(default_factory=Constraints)
    answer_shape: str = Field("summary", description="value | list | count | timeline | summary | yes_no")
    expansions: list[str] = Field(default_factory=list, description="alternative names or terms for key words")


class Breakdown(QueryPlan):
    """ask_memory's breakdown: the question itself is given separately (D-050)."""
    question: str = Field("", description="not needed here: ask_memory's own `question` is used")


# ---------------------------------------------------------------- strict JSON schema for the server's own LLM call
_window = {"type": ["object", "null"], "additionalProperties": False, "required": ["from", "to"],
           "properties": {"from": {"type": ["string", "null"]}, "to": {"type": ["string", "null"]}}}
DECOMPOSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["mentions", "ask", "constraints", "answer_shape", "expansions"],
    "properties": {
        "mentions": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["text", "type", "role"],
            "properties": {"text": {"type": "string"},
                           "type": {"type": ["string", "null"], "enum": [*ENTITY_TYPES, None]},
                           "role": {"type": "string", "enum": ROLES}}}},
        "ask": {"type": "object", "additionalProperties": False,
                "required": ["what", "relation", "attribute", "target_type"],
                "properties": {"what": {"type": "string"},
                               "relation": {"type": ["string", "null"], "enum": [*LINK_TYPES, None]},
                               "attribute": {"type": ["string", "null"]},
                               "target_type": {"type": ["string", "null"], "enum": [*ENTITY_TYPES, None]}}},
        "constraints": {"type": "object", "additionalProperties": False,
                        "required": ["time", "message_time", "as_of", "status", "sources", "domain", "context"],
                        "properties": {"time": _window, "message_time": _window,
                                       "as_of": {"type": ["string", "null"]},
                                       "status": {"type": "string", "enum": STATUSES},
                                       "sources": {"type": "array", "items": {"type": "string", "enum": CHANNELS}},
                                       "domain": {"type": ["string", "null"], "enum": ["personal", "business", None]},
                                       "context": {"type": ["string", "null"]}}},
        "answer_shape": {"type": "string", "enum": ANSWER_SHAPES},
        "expansions": {"type": "array", "items": {"type": "string"}},
    },
}


# ---------------------------------------------------------------- dates
_DATE = re.compile(r"^(\d{4})(?:-(\d{2}))?(?:-(\d{2}))?$")


def date_bounds(value: str | None) -> tuple[str | None, str | None]:
    """'2026' → (2026-01-01, 2026-12-31); '2026-06' → (2026-06-01, 2026-06-30); full date → itself.
    The single helper for partial-date ordering (D-009). None/invalid → (None, None)."""
    if not value:
        return None, None
    m = _DATE.match(value.strip()[:10])
    if not m:
        return None, None
    y, mo, d = int(m.group(1)), m.group(2), m.group(3)
    if d:
        return f"{y:04d}-{int(mo):02d}-{int(d):02d}", f"{y:04d}-{int(mo):02d}-{int(d):02d}"
    if mo:
        last = calendar.monthrange(y, int(mo))[1]
        return f"{y:04d}-{int(mo):02d}-01", f"{y:04d}-{int(mo):02d}-{last:02d}"
    return f"{y:04d}-01-01", f"{y:04d}-12-31"


def window_bounds(w: Window | None) -> tuple[str | None, str | None]:
    if not w:
        return None, None
    return date_bounds(w.start)[0], date_bounds(w.end)[1]


def could_overlap(valid_from: str | None, valid_to: str | None, lo: str | None, hi: str | None) -> bool:
    """True if a fact valid [valid_from, valid_to] could have been true at some point in [lo, hi].
    Unknown start/end are open; partial dates use their widest reading (ended '2026-07' = up to 31 July)."""
    earliest_start = date_bounds(valid_from)[0]
    latest_end = date_bounds(valid_to)[1]
    if hi and earliest_start and earliest_start > hi:
        return False
    if lo and latest_end and latest_end < lo:
        return False
    return True


# ---------------------------------------------------------------- validation
def normalize(raw: dict | QueryPlan, schema=None, today: str | None = None) -> tuple[QueryPlan, list[str]]:
    """Validate a plan from any source against the user's merged schema (types, relations, synonyms). Returns
    (plan, warnings); never raises for content problems. Channels and domains are open vocabularies (lowercased)."""
    plan = raw.model_copy(deep=True) if isinstance(raw, QueryPlan) else QueryPlan.model_validate(raw)
    warnings: list[str] = []
    if not today:
        from kb import timeutil
        today = timeutil.local_date(timeutil.now_utc()).isoformat()
    schema = schema or _BASE
    etypes = [n for n, d in schema.entity_types.items() if not d.get("reserved")]
    ltypes = list(schema.link_types)

    def etype(name: str | None, where: str) -> str | None:
        if name is None:
            return None
        n = registry.normalize_type(name, schema)
        if n in etypes:
            if n != name:
                warnings.append(f"{where}: type '{name}' read as '{n}'")
            return n
        warnings.append(f"{where}: unknown type '{name}' ignored")
        return None

    mentions = []
    for m in plan.mentions:
        text = m.text.strip()
        if not text:
            continue
        m.type = etype(m.type, f"mention '{text}'")
        if m.role not in ROLES:
            m.role = "subject"
        if text.lower() in ME_WORDS:
            text, m.type = "me", "person"
        mentions.append(Mention(text=text, type=m.type, role=m.role))
    if len(mentions) > MAX_MENTIONS:
        warnings.append(f"{len(mentions)} mentions; only the first {MAX_MENTIONS} are used")
        mentions = mentions[:MAX_MENTIONS]
    plan.mentions = mentions

    if plan.ask.relation is not None and plan.ask.relation not in ltypes:
        norm = registry.normalize_type(plan.ask.relation, schema, "link_types")
        if norm in ltypes:
            warnings.append(f"relation '{plan.ask.relation}' read as '{norm}'")
            plan.ask.relation = norm
        else:
            warnings.append(f"unknown relation '{plan.ask.relation}' ignored")
            plan.ask.relation = None

    plan.ask.target_type = etype(plan.ask.target_type, "target_type")
    if plan.ask.attribute:
        plan.ask.attribute = re.sub(r"[^a-z0-9_]", "_", plan.ask.attribute.strip().lower())[:40] or None

    c = plan.constraints
    for name in ("time", "message_time"):
        w = getattr(c, name)
        if w is None:
            continue
        for part in ("start", "end"):
            v = getattr(w, part)
            if v and date_bounds(v) == (None, None):
                warnings.append(f"constraints.{name}.{'from' if part == 'start' else 'to'} '{v}' is not a date; ignored")
                setattr(w, part, None)
        lo, hi = window_bounds(w)
        if lo and hi and lo > hi:
            warnings.append(f"constraints.{name}: from is after to; swapped")
            w.start, w.end = w.end, w.start
        if not w.start and not w.end:
            setattr(c, name, None)
    if c.as_of and date_bounds(c.as_of) == (None, None):
        warnings.append(f"constraints.as_of '{c.as_of}' is not a date; using today")
        c.as_of = None
    if c.status not in STATUSES:
        warnings.append(f"unknown status '{c.status}'; using 'any'")
        c.status = "any"
    c.sources = list(dict.fromkeys(s.strip().lower() for s in c.sources if s and s.strip()))[:10]
    kinds = []
    for k in c.event_kinds:
        n = registry.event_kind(k, schema) if hasattr(schema, "event_kinds") else None
        if n:
            kinds.append(n)
        else:
            warnings.append(f"unknown event kind '{k}' ignored")
    c.event_kinds = list(dict.fromkeys(kinds))
    c.domain = c.domain.strip().lower()[:40] or None if c.domain else None
    if plan.answer_shape not in ANSWER_SHAPES:
        warnings.append(f"unknown answer_shape '{plan.answer_shape}'; using 'summary'")
        plan.answer_shape = "summary"
    exp = list(dict.fromkeys(e for e in (x.strip() for x in plan.expansions) if e))
    if len(exp) > MAX_EXPANSIONS:
        warnings.append(f"{len(exp)} expansions; only the first {MAX_EXPANSIONS} are used")
    plan.expansions = exp[:MAX_EXPANSIONS]
    if not plan.question.strip():
        warnings.append("the plan has no question text; keyword search will use the mentions only")
    return plan, warnings


def to_dict(plan: QueryPlan) -> dict:
    return plan.model_dump(by_alias=True)


def describe(plan: QueryPlan) -> str:
    """One-paragraph rendering for the answer prompt."""
    c = plan.constraints
    parts = [f"about: {', '.join(f'{m.text} ({m.type or 'any type'})' for m in plan.mentions) or '(no named things)'}",
             f"asked: {plan.ask.what or '-'}" + (f" [relation {plan.ask.relation}]" if plan.ask.relation else "")
             + (f" [attribute {plan.ask.attribute}]" if plan.ask.attribute else "")
             + (f" [answer is a {plan.ask.target_type}]" if plan.ask.target_type else "")]
    if c.time:
        parts.append(f"period: {c.time.start or '…'} to {c.time.end or '…'}")
    if c.message_time:
        parts.append(f"messages received: {c.message_time.start or '…'} to {c.message_time.end or '…'}")
    if c.as_of:
        parts.append(f"as of: {c.as_of}")
    if c.status != "any":
        parts.append(f"status: {c.status}")
    if c.sources:
        parts.append(f"sources: {', '.join(c.sources)}")
    parts.append(f"answer shape: {plan.answer_shape}")
    return "; ".join(parts)


# ---------------------------------------------------------------- examples (decompose prompt + query_schema)
EXAMPLES = [
    {"question": "Where did Dev work in June 2026?",
     "mentions": [{"text": "Dev", "type": "person", "role": "subject"}],
     "ask": {"what": "his employer", "relation": "works_at", "attribute": None, "target_type": "organization"},
     "constraints": {"time": {"from": "2026-06-01", "to": "2026-06-30"}, "message_time": None, "as_of": None,
                     "status": "any", "sources": [], "domain": "personal"},
     "answer_shape": "value", "expansions": ["job", "employer"]},
    {"question": "Who do I know at Loomwork?",
     "mentions": [{"text": "Loomwork", "type": "organization", "role": "subject"},
                  {"text": "me", "type": "person", "role": "context"}],
     "ask": {"what": "people who work there", "relation": "works_at", "attribute": None, "target_type": "person"},
     "constraints": {"time": None, "message_time": None, "as_of": None, "status": "current", "sources": [],
                     "domain": "personal"},
     "answer_shape": "list", "expansions": []},
    {"question": "What did Priya say about the budget in last Tuesday's call?",
     "mentions": [{"text": "Priya", "type": "person", "role": "subject"},
                  {"text": "budget", "type": None, "role": "context"}],
     "ask": {"what": "what she said about the budget", "relation": None, "attribute": None, "target_type": None},
     "constraints": {"time": None, "message_time": {"from": "2026-10-13", "to": "2026-10-13"}, "as_of": None,
                     "status": "any", "sources": ["zoom"], "domain": None},
     "answer_shape": "summary", "expansions": ["spend", "cost"]},
    {"question": "How is CPID calculated?",
     "mentions": [{"text": "CPID", "type": "metric", "role": "subject"}],
     "ask": {"what": "its formula", "relation": "computed_from", "attribute": "definition", "target_type": None},
     "constraints": {"time": None, "message_time": None, "as_of": None, "status": "current", "sources": [],
                     "domain": "business"},
     "answer_shape": "value", "expansions": ["cost per incremental dollar"]},
]
