"""Corrections as checked operations (plan 6.2, D-032). The caller's AI turns the owner's words into these; code
checks every one before anything is written. A correction acts only on what it names — it never edits other facts
(prototype error #1).

  retract_fact   it was never true                 end_fact       it was true, no longer (ended: partial date)
  add_fact       the right fact                    set_detail     a detail is wrong or missing
  fix_dates      the dates of a fact are wrong     remove_detail  a detail is wrong
  confirm_claim  "yes, that's right"
  not_same       two entries are different things  same           two entries are the same (merge)
  split          one entry is really two           answer_only    the facts are right; the answer was worded wrong
  event_status   an event happened / was cancelled event_date     an event's date is wrong
  add_event      a missing event                   add_series     a recurring schedule (replaces one)
  end_series     a schedule stopped
  ask_owner      unclear (never vs no longer): a question back to the owner, nothing changed"""
from typing import Annotated, Any, Literal, Union

from pydantic import BaseModel, Field

from kb.extract import dates
from kb.schema import registry
from kb.services.context import ctx
from kb.store import nodes

_PD = Field(None, description="partial date: 2026, 2026-07 or 2026-07-15")


class NewEntity(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    type: str = Field(description="an entity type (person, organization, place, …)")


Ref = Union[str, NewEntity]


class RetractFact(BaseModel):
    op: Literal["retract_fact"]
    link_id: str
    node_id: str | None = Field(None, description="one end of the fact, if it is not in the answer")


class EndFact(BaseModel):
    op: Literal["end_fact"]
    link_id: str
    ended: str | None = Field(None, description="when it stopped being true (partial date); default today")
    node_id: str | None = None


class AddFact(BaseModel):
    op: Literal["add_fact"]
    from_: Ref = Field(alias="from", description="an entity id, or {name, type} for a new entity")
    type: str
    to: Ref
    attributes: dict[str, Any] = Field(default_factory=dict)
    valid_from: str | None = _PD
    valid_to: str | None = _PD
    model_config = {"populate_by_name": True}


class FixDates(BaseModel):
    op: Literal["fix_dates"]
    link_id: str
    valid_from: str | None = Field(None, description="the right start (partial date); null = unknown")
    valid_to: str | None = Field(None, description="the right end; null = still true")
    node_id: str | None = None


class SetDetail(BaseModel):
    op: Literal["set_detail"]
    node_id: str
    key: str
    value: Any


class RemoveDetail(BaseModel):
    op: Literal["remove_detail"]
    node_id: str
    key: str


class ConfirmClaim(BaseModel):
    op: Literal["confirm_claim"]
    link_id: str | None = None
    node_id: str | None = None
    key: str | None = Field(None, description="for a detail claim: the detail name (with node_id)")


class NotSame(BaseModel):
    op: Literal["not_same"]
    a: str
    b: str


class Same(BaseModel):
    op: Literal["same"]
    keep: str
    drop: str


class Split(BaseModel):
    op: Literal["split"]
    node_id: str
    new_name: str
    link_ids: list[str] = Field(description="the facts that belong to the new entry")
    aliases: list[str] = Field(default_factory=list)


class EventStatus(BaseModel):
    op: Literal["event_status"]
    event_id: str
    status: Literal["happened", "planned", "cancelled"]


class EventDate(BaseModel):
    op: Literal["event_date"]
    event_id: str
    occurred_on: str = Field(description="partial date")


class AddEvent(BaseModel):
    op: Literal["add_event"]
    kind: str
    title: str | None = None
    occurred_on: str
    status: Literal["happened", "planned", "cancelled"] = "happened"
    participants: list[str] = Field(default_factory=list, description="entity ids (the owner's own id for 'me')")
    place_id: str | None = None
    context_id: str | None = None


class AddSeries(BaseModel):
    op: Literal["add_series"]
    title: str
    kind: str
    rule: str = Field(description="daily | weekly: tue 19:00 | every 2 weeks: sat | monthly: 2nd thu | monthly: day 15 "
                                  "| yearly: 03-14")
    participants: list[str] = Field(default_factory=list)
    place_id: str | None = None
    context_id: str | None = None
    valid_from: str | None = None
    replaces: str | None = Field(None, description="series id of the schedule this replaces")


class EndSeries(BaseModel):
    op: Literal["end_series"]
    series_id: str
    ended: str | None = Field(None, description="partial date; default today")


class AnswerOnly(BaseModel):
    op: Literal["answer_only"]
    why: str


class AskOwner(BaseModel):
    op: Literal["ask_owner"]
    question: str


Operation = Annotated[Union[RetractFact, EndFact, FixDates, AddFact, SetDetail, RemoveDetail, ConfirmClaim, NotSame, Same,
                            Split, EventStatus, EventDate, AddEvent, AddSeries, EndSeries, AnswerOnly, AskOwner],
                      Field(discriminator="op")]


class Changes(BaseModel):
    operations: list[Operation] = Field(min_length=1, max_length=20)


# ---------------------------------------------------------------- checks
class Checked(BaseModel):
    operations: list[Operation]
    errors: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    ask_owner: str | None = None


def _context_entities(c, answer=None, node_id: str | None = None) -> dict:
    ids = set(answer.node_ids if answer else [])
    if node_id:
        ids.add(node_id)
    out = {}
    for i in ids:
        try:
            out[i] = nodes.load_node(c.kp, i)
        except nodes.NodeNotFound:
            pass
    return out


def check(user_id: str, changes: Changes, answer=None, node_id: str | None = None) -> Checked:
    """Every id must exist; fact ids must belong to an entry the correction or the answer is about; types,
    directions and dates checked as in Phase 4. Returns normalized operations and errors (nothing written)."""
    c = ctx(user_id)
    schema = c.schema
    out = Checked(operations=list(changes.operations))
    errs, notes = out.errors, out.notes
    ents = _context_entities(c, answer, node_id)

    def entity(i: str, where: str):
        if i in ents:
            return ents[i]
        try:
            e = nodes.load_node(c.kp, i)
        except (nodes.NodeNotFound, ValueError):
            errs.append(f"{where}: {i} is not a known entry")
            return None
        if e.tombstone:
            errs.append(f"{where}: {i} was merged or deleted")
            return None
        ents[e.id] = e
        return e

    def fact(link_id: str, hint: str | None, where: str):
        if hint:
            entity(hint, where)
        for e in list(ents.values()):
            for l in e.links:
                if l.id == link_id:
                    return l
        errs.append(f"{where}: fact {link_id} is not a fact of the entries involved — give node_id (one end of it)")
        return None

    if any(isinstance(o, AskOwner) for o in out.operations):
        if len(out.operations) > 1:
            errs.append("ask_owner must be the only operation: ask first, correct after the answer")
        out.ask_owner = next(o.question for o in out.operations if isinstance(o, AskOwner))
        return out

    for n, o in enumerate(out.operations):
        where = f"operations[{n}] ({o.op})"
        if isinstance(o, (RetractFact, EndFact)):
            l = fact(o.link_id, o.node_id, where)
            if l is not None and l.status.value == "retracted":
                errs.append(f"{where}: that fact is already withdrawn")
            if isinstance(o, EndFact):
                if o.ended and not dates.valid_partial(o.ended):
                    errs.append(f"{where}: ended {o.ended!r} is not a date")
                elif l is not None and l.valid_to:
                    notes.append(f"{where}: the fact already ended {l.valid_to}; the end date is replaced")
        elif isinstance(o, FixDates):
            fact(o.link_id, o.node_id, where)
            for f in ("valid_from", "valid_to"):
                v = getattr(o, f)
                if v and not dates.valid_partial(v):
                    errs.append(f"{where}: {f} {v!r} is not a date")
            if o.valid_from and o.valid_to and o.valid_to < o.valid_from[:len(o.valid_to)]:
                errs.append(f"{where}: it cannot end ({o.valid_to}) before it starts ({o.valid_from})")
        elif isinstance(o, AddFact):
            lt = registry.normalize_type(o.type, schema, "link_types")
            if lt not in schema.link_types:
                errs.append(f"{where}: unknown relation {o.type!r} (see the correct tool's description)")
                continue
            o.type = lt
            types = []
            for side in ("from_", "to"):
                ref = getattr(o, side)
                if isinstance(ref, NewEntity):
                    t = registry.normalize_type(ref.type, schema)
                    if t not in schema.entity_types or schema.entity_types[t].get("reserved"):
                        errs.append(f"{where}: unknown entity type {ref.type!r} for {ref.name!r}")
                        t = None
                    else:
                        ref.type = t
                    types.append(t)
                else:
                    e = entity(ref, where)
                    types.append(e.type if e else None)
            d = schema.link_types[lt]
            ok = lambda a, b: (a in d["from"] or "*" in d["from"]) and (b in d["to"] or "*" in d["to"])
            if None not in types and not ok(*types):
                if ok(types[1], types[0]):
                    o.from_, o.to = o.to, o.from_
                    notes.append(f"{where}: {lt} goes {d['from']} → {d['to']}: reversed")
                else:
                    errs.append(f"{where}: {lt} cannot link a {types[0]} to a {types[1]}")
            for f in ("valid_from", "valid_to"):
                v = getattr(o, f)
                if v and not dates.valid_partial(v):
                    errs.append(f"{where}: {f} {v!r} is not a date")
        elif isinstance(o, (SetDetail, RemoveDetail)):
            e = entity(o.node_id, where)
            o.key = o.key.strip().lower().replace(" ", "_")[:40]
            if isinstance(o, RemoveDetail) and e is not None and o.key not in {**e.free_attributes, **e.attributes}:
                errs.append(f"{where}: {e.name} has no detail {o.key!r}")
            if isinstance(o, SetDetail) and e is not None:
                at = schema.entity_types.get(e.type, {}).get("attributes", {}).get(o.key)
                if at:
                    try:
                        o.value = registry._coerce(o.value, at, f"{e.name}.{o.key}")
                    except registry.SchemaError as x:
                        errs.append(f"{where}: {x}")
        elif isinstance(o, ConfirmClaim):
            if o.link_id:
                l = fact(o.link_id, o.node_id, where)
                if l is not None and l.status.value != "proposed":
                    errs.append(f"{where}: that fact is not an unconfirmed claim")
            elif o.node_id and o.key:
                e = entity(o.node_id, where)
                if e is not None and o.key not in (e.claims or {}):
                    errs.append(f"{where}: {e.name} has no unconfirmed {o.key!r}")
            else:
                errs.append(f"{where}: give link_id, or node_id and key")
        elif isinstance(o, (EventStatus, EventDate)):
            from kb.timeline.find import event_by_id
            if event_by_id(c.kp, o.event_id) is None:
                errs.append(f"{where}: event {o.event_id} not found (timeline shows event ids)")
            if isinstance(o, EventDate) and not dates.valid_partial(o.occurred_on):
                errs.append(f"{where}: {o.occurred_on!r} is not a date")
        elif isinstance(o, (AddEvent, AddSeries)):
            k = registry.event_kind(o.kind, schema)
            if k is None:
                errs.append(f"{where}: unknown event kind {o.kind!r} (see the correct tool's description)")
            else:
                o.kind = k
            for i in [*o.participants, *(x for x in (o.place_id, o.context_id) if x)]:
                entity(i, where)
            if isinstance(o, AddEvent) and not dates.valid_partial(o.occurred_on):
                errs.append(f"{where}: {o.occurred_on!r} is not a date")
            if isinstance(o, AddSeries):
                from kb.timeline import rules as rules_mod
                try:
                    o.rule = rules_mod.parse(o.rule).text()
                except rules_mod.RuleError as x:
                    errs.append(f"{where}: {x}")
                if o.replaces and not _series(c, o.replaces):
                    errs.append(f"{where}: schedule {o.replaces} not found")
        elif isinstance(o, EndSeries):
            s = _series(c, o.series_id)
            if s is None:
                errs.append(f"{where}: schedule {o.series_id} not found (timeline shows series ids)")
            elif s.valid_to:
                notes.append(f"{where}: the schedule already ended {s.valid_to}; the end is replaced")
            if o.ended and not dates.valid_partial(o.ended):
                errs.append(f"{where}: {o.ended!r} is not a date")
        elif isinstance(o, NotSame):
            entity(o.a, where), entity(o.b, where)
            if o.a == o.b:
                errs.append(f"{where}: a and b are the same id")
        elif isinstance(o, Same):
            k, d_ = entity(o.keep, where), entity(o.drop, where)
            if k is not None and d_ is not None and k.type != d_.type:
                errs.append(f"{where}: cannot merge a {d_.type} into a {k.type}")
        elif isinstance(o, Split):
            e = entity(o.node_id, where)
            if e is not None:
                mine = {l.id for l in e.links}
                bad = [i for i in o.link_ids if i not in mine]
                if bad:
                    errs.append(f"{where}: facts {bad} are not facts of {e.name}")
    return out


def _series(c, sid: str):
    from kb.timeline.series import all_series
    return next((s for s in all_series(c.kp) if s.id == sid and s.status == "active"), None)


# ---------------------------------------------------------------- the contract for client AIs
EXAMPLES = [
    {"said": "Priya is at Globex now, not Acme (she moved in November).",
     "changes": {"operations": [
         {"op": "end_fact", "link_id": "<Priya works_at Acme>", "ended": "2026-11"},
         {"op": "add_fact", "from": "<Priya's id>", "type": "works_at", "to": {"name": "Globex", "type": "organization"},
          "valid_from": "2026-11"}]}},
    {"said": "Dev never worked at Acme — I had that wrong.",
     "changes": {"operations": [{"op": "retract_fact", "link_id": "<Dev works_at Acme>"}]}},
    {"said": "Priya doesn't work at Acme.",
     "changes": {"operations": [{"op": "ask_owner",
                                 "question": "Did Priya use to work at Acme (she left), or was that never right?"}]}},
    {"said": "That's a different Sam — Sam Patel is from work, not the running club.",
     "changes": {"operations": [{"op": "not_same", "a": "<Sam Okafor>", "b": "<Sam Patel>"}]}},
    {"said": "Yes, Maya is Dev's daughter.",
     "changes": {"operations": [{"op": "confirm_claim", "link_id": "<Dev related_to Maya>"}]}},
    {"said": "Dev started at the rail company in July 2026, not 2027.",
     "changes": {"operations": [{"op": "fix_dates", "link_id": "<Dev works_at rail company>",
                                 "valid_from": "2026-07", "valid_to": None}]}},
    {"said": "Thanksgiving with Claire got cancelled — they're coming at Christmas instead.",
     "changes": {"operations": [{"op": "event_status", "event_id": "<the Thanksgiving visit>", "status": "cancelled"},
                                {"op": "add_event", "kind": "visit", "title": "Christmas visit",
                                 "occurred_on": "2026-12-25", "status": "planned",
                                 "participants": ["<me>", "<Claire>"]}]}},
    {"said": "Book club is on the second Thursday at 7pm now.",
     "changes": {"operations": [{"op": "add_series", "title": "Book club", "kind": "meeting",
                                 "rule": "monthly: 2nd thu 19:00", "context_id": "<Book club>",
                                 "replaces": "<the old book club schedule, if any>"}]}},
    {"said": "Leo is 5 now.", "changes": {"operations": [{"op": "set_detail", "node_id": "<Leo>", "key": "age",
                                                          "value": "5"}]}},
]


def _ops_help() -> str:
    import typing
    ops = typing.get_args(typing.get_args(Operation)[0])
    return "; ".join(f"{c.model_fields['op'].annotation.__args__[0]}("
                     + ", ".join(f.alias or n for n, f in c.model_fields.items() if n != "op") + ")" for c in ops)


HOW_TO = (
    "Turn what the owner said into changes = {operations: [...]}, naming exact ids (from ask_memory's material, "
    "get_answer or get_node). never true → retract_fact; no longer true → end_fact (+ add_fact for what replaced it); "
    "wrong dates on a fact → fix_dates; an event happened / was cancelled → event_status; its date → event_date; a "
    "missing event → add_event; a recurring schedule → add_series (replaces the old one) / end_series; a wrong or "
    "missing detail → set_detail / remove_detail; 'yes, that's right' → confirm_claim; different things → not_same; "
    "the same thing → same (merges them); one entry that is two → split; facts fine but the answer worded wrong → "
    "answer_only. If it is unclear whether something was never true or is just no longer true, use ask_owner alone "
    "with one short question. A new thing in add_fact / add_event can be {name, type} instead of an id. Dates ISO, "
    "partial allowed. Operations and their fields: ")


def tool_help() -> str:
    """The correct tool's description for AI apps (D-050): the format, without a separate correction_schema call."""
    return HOW_TO + _ops_help() + "."


def schema_for(user_id: str) -> dict:
    c = ctx(user_id)
    return {
        "how_to": ("Turn what the owner said into operations naming exact ids (from get_answer's citations / material "
                   "or get_node). never true → retract_fact; no longer true → end_fact (+ add_fact for what replaced "
                   "it); wrong dates on a fact → fix_dates; an event happened / was cancelled → event_status; its date → event_date; a missing event → add_event; a recurring schedule → add_series (replaces the old one) / end_series; a wrong or missing detail → set_detail / remove_detail; 'yes, that's right' → confirm_claim; "
                   "different things → not_same; the same thing → same; one entry that is two → split; facts fine but "
                   "the answer worded wrong → answer_only. If it is unclear whether something was never true or is "
                   "just no longer true, use ask_owner alone with one short question. Then call correct(text, "
                   "answer_id or node_id, changes)."),
        "json_schema": Changes.model_json_schema(by_alias=True),
        "entity_types": [n for n, d in c.schema.entity_types.items() if not d.get("reserved")],
        "link_types": {n: {"from": d["from"], "to": d["to"]} for n, d in c.schema.link_types.items()},
        "event_kinds": [n for n, d in c.schema.event_kinds.items() if not d.get("reserved")],
        "examples": EXAMPLES,
    }
