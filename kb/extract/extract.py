"""Extract as an AI task (plan Phase 4.2, D-022, D-030): the caller's AI reads one kept message and proposes facts.

This module builds the task input (the message, its thread, the user, candidate entities with their current facts,
the schema), turns a submitted result into a Proposal, and registers the task kind. One task per kept message
(D-030 item 1). The code checks (4.4), resolution (4.5) and review by exception (4.6) are applied to the proposal
by kb.extract.checks / resolve / review_split as they are built; until then a proposal waits for the owner whole.

Knowledge is read here, in the extraction layer — content never reads it (D-019)."""

from kb import timeutil, trace
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.ids import uuid7
from kb.ingest.triage import _me, _thread
from kb.schema.models import (Invalidation, Proposal, ProposedEntity, ProposedEvent, ProposedLink, ProposedSeries,
                              Resolution, Source)
from kb.services.context import ctx, embedder
from kb.store import links as links_mod
from kb.store import names, nodes
from kb.store.vectors import EntityVectors
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

KIND = "extract"
TEXT_MAX = 12_000
CANDIDATES_MAX = 30
FACTS_PER_ENTITY = 20
ENDED_PER_ENTITY = 5                # the most recent ended facts, so "never true" can reach them (D-036 2)
VECTOR_K, VECTOR_MIN = 10, 0.6
PHRASE_HITS_MAX = 15

_KV = {"type": "array", "maxItems": 30, "items": {
    "type": "object", "additionalProperties": False, "required": ["key", "value"],
    "properties": {"key": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,39}$"},
                   "value": {"type": "string", "maxLength": 500}}}}
_KV_E = {"type": "array", "maxItems": 30, "items": {                # entity details: with the quote that states them
    "type": "object", "additionalProperties": False, "required": ["key", "value"],
    "properties": {"key": {"type": "string", "pattern": "^[a-z][a-z0-9_]{0,39}$"},
                   "value": {"type": "string", "maxLength": 500},
                   "evidence": {"type": ["string", "null"], "maxLength": 300,
                                "description": "an exact quote from the message that states this detail"}}}}
_DATE = {"type": ["string", "null"], "pattern": r"^\d{4}(-\d{2}(-\d{2})?)?$"}
_WHEN = {"type": ["string", "null"], "maxLength": 80,
         "description": "the exact words in the message that gave the date, e.g. 'next Monday'"}
OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["entities", "links", "invalidations", "events", "no_facts_reason"],
    "properties": {
        "entities": {"type": "array", "maxItems": 60, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["ref", "existing_id", "type", "name", "aliases", "attributes", "possible_same_as",
                         "same_as_reason"],
            "properties": {
                "ref": {"type": "string", "maxLength": 60},
                "existing_id": {"type": ["string", "null"]},
                "type": {"type": "string", "maxLength": 40},
                "name": {"type": "string", "minLength": 1, "maxLength": 300},
                "aliases": {"type": "array", "items": {"type": "string", "maxLength": 300}, "maxItems": 20},
                "attributes": _KV_E,
                "possible_same_as": {"type": "array", "items": {"type": "string"}, "maxItems": 5},
                "same_as_reason": {"type": ["string", "null"], "maxLength": 300}}}},
        "links": {"type": "array", "maxItems": 80, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["from_ref", "type", "to_ref", "attributes", "valid_from", "valid_to", "when_text",
                         "evidence", "confidence"],
            "properties": {
                "from_ref": {"type": "string"}, "type": {"type": "string", "maxLength": 40},
                "to_ref": {"type": "string"}, "attributes": _KV, "valid_from": _DATE, "valid_to": _DATE,
                "when_text": _WHEN,
                "evidence": {"type": "string", "minLength": 1, "maxLength": 300,
                             "description": "an exact quote from the message"},
                "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                "ended": {"type": "boolean", "description": "over, but the message does not say when "
                                                            "('my old job at …', 'used to')"}}}},
        "invalidations": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False, "required": ["link_id", "action", "at", "evidence"],
            "properties": {
                "link_id": {"type": "string"}, "action": {"enum": ["close", "retract"]}, "at": _DATE,
                "evidence": {"type": "string", "minLength": 1, "maxLength": 300}}}},
        "events": {"type": "array", "maxItems": 20, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["kind", "occurred_on", "when_text", "participants", "context_ref"],
            "properties": {
                "kind": {"type": "string", "maxLength": 40,
                         "description": "encounter, meeting, call, meal, trip, visit, celebration, appointment, "
                                        "email_exchange or other (input.schema.event_kinds)"},
                "occurred_on": _DATE, "when_text": _WHEN,
                "participants": {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 30},
                "context_ref": {"type": ["string", "null"]},
                "title": {"type": ["string", "null"], "maxLength": 200},
                "status": {"enum": ["happened", "planned", "cancelled"],
                           "description": "planned = not happened yet; cancelled = called off"},
                "ends_on": _DATE, "at": {"type": ["string", "null"], "pattern": "^\\d{2}:\\d{2}$"},
                "place_ref": {"type": ["string", "null"]}}}},
        "no_facts_reason": {"type": ["string", "null"], "maxLength": 300},
        "series": {"type": "array", "maxItems": 10, "description": "recurring schedules (book club, weekly game)",
                   "items": {"type": "object", "additionalProperties": False,
                             "required": ["title", "kind", "rule", "participants", "evidence"],
                             "properties": {
                                 "title": {"type": "string", "minLength": 1, "maxLength": 200},
                                 "kind": {"type": "string", "maxLength": 40},
                                 "rule": {"type": "string", "maxLength": 60,
                                          "description": "daily | weekly: tue 19:00 | every 2 weeks: sat | "
                                                         "monthly: 2nd thu | monthly: day 15 | yearly: 03-14"},
                                 "participants": {"type": "array", "items": {"type": "string"}, "maxItems": 30},
                                 "place_ref": {"type": ["string", "null"]},
                                 "context_ref": {"type": ["string", "null"]},
                                 "valid_from": _DATE, "when_text": _WHEN,
                                 "evidence": {"type": "string", "minLength": 1, "maxLength": 300},
                                 "replaces": {"type": ["string", "null"],
                                              "description": "series_id of a schedule in candidates it replaces"}}}},
    },
}

GUIDANCE = {
    "personal": "Personal notes: family, friends, where people live and work, groups and their schedules, dated "
                "encounters. 'I', 'me', 'my' in the user's own notes mean the user (input.me).",
    "business": "Work threads: an answered question is a fact; a table, column, metric, rule or process explained "
                "in a thread is a fact (prototype finding 2). Skip ticket logistics (who is looking into what, "
                "thanks, 'on it').",
}


# ---------------------------------------------------------------- task input
def reference_date(s: Source) -> dict:
    """The date relative words are measured from: the message's reference_time if it is a full date, else when
    it was received."""
    if s.reference_time and len(s.reference_time) == 10:
        d = timeutil.period_start(s.reference_time)
    else:
        d = timeutil.local_date(s.received_at)     # the user's day, not UTC's
    return {"date": d.isoformat(), "weekday": d.strftime("%A")}


def _fact(kp, eid: str, l, names_cache: dict) -> dict:
    other = l.to_id if l.from_id == eid else l.from_id
    if other not in names_cache:
        try:
            names_cache[other] = nodes.load_node(kp, other, follow_merges=False).name
        except nodes.NodeNotFound:
            names_cache[other] = "?"
    return {"link_id": l.id, "from": names_cache.get(l.from_id, "?"), "type": l.type, "to": names_cache.get(l.to_id, "?"),
            **({"attributes": l.attributes} if l.attributes else {}),
            **({"valid_from": l.valid_from} if l.valid_from else {}),
            **({"valid_to": l.valid_to} if l.valid_to else {}),
            **({"ended_by": l.ended_by} if l.ended_by and not l.valid_to else {}),
            **({"ended": True} if not links_mod.is_current(l) else {}),
            **({"status": str(l.status.value)} if l.status.value != "confirmed" else {})}


def _end(l) -> str:
    return l.valid_to or l.ended_by or ""


def _ended(l) -> bool:
    """Over (an end date, or ended by a message's date) — not withdrawn, not a plan."""
    return bool(_end(l)) and l.status.value != "retracted" and l.expired_at is None and not links_mod.is_current(l) \
        and not (l.valid_from and timeutil.period_start(l.valid_from) > timeutil.now_utc().date())


def _card(kp, e, names_cache: dict) -> dict:
    names_cache[e.id] = e.name
    current = sorted((l for l in e.links if links_mod.is_current(l)), key=lambda l: (l.type, l.id))
    ended = sorted((l for l in e.links if _ended(l)), key=lambda l: (_end(l), l.id), reverse=True)
    keep = [*current[:FACTS_PER_ENTITY - min(len(ended), ENDED_PER_ENTITY)], *ended[:ENDED_PER_ENTITY]]
    from kb.timeline.series import involving
    schedules = [{"series_id": s.id, "title": s.title, "kind": s.kind, "rule": s.rule, "valid_from": s.valid_from}
                 for s in involving(kp, {e.id})]
    return {"id": e.id, "type": e.type, "name": e.name, "aliases": e.aliases[:10],
            **({"schedules": schedules} if schedules else {}),
            "attributes": {k: v for k, v in {**e.free_attributes, **e.attributes}.items() if not str(k).startswith("_")},
            **({"claims": {k: [c.value for c in v] for k, v in e.claims.items()}} if e.claims else {}),
            "summary": e.summary[:300],
            "facts": [_fact(kp, e.id, l, names_cache) for l in keep[:FACTS_PER_ENTITY]]}


def _candidate_ids(c, s: Source) -> list[str]:
    from kb.ingest.mentions import phrases
    ids = list(dict.fromkeys(m.entity_id for m in s.mentions))
    if s.classification:
        ids += [i for i in s.classification.mentions if i not in ids]
    hits = names.lookup_many(c.kp, phrases(s.text[:TEXT_MAX]), c.split)
    for key in sorted(hits, key=len, reverse=True):              # longest phrases first
        for h in hits[key][:3]:
            if h.id not in ids and len(ids) < CANDIDATES_MAX + PHRASE_HITS_MAX:
                ids.append(h.id)
    import re
    for word in dict.fromkeys(re.findall(r"\b[A-Z][a-z]{2,}\b", s.text[:TEXT_MAX])):   # first names: Tom → Tom Henderson
        for es in names.prefix(c.kp, word, {"person"}, limit=3, split=c.split).values():
            for h in es:
                if h.id not in ids and len(ids) < CANDIDATES_MAX + PHRASE_HITS_MAX:
                    ids.append(h.id)
    emb = embedder()
    vec = EntityVectors(c.kp.vectors, emb.model_name, emb.dimensions)
    ids += [eid for _t, eid, score in vec.search(emb.embed([s.text[:2000]])[0], k=VECTOR_K)
            if score >= VECTOR_MIN and eid not in ids]
    return ids


def build_input(user_id: str, s: Source) -> dict:
    from kb import contexts
    c = ctx(user_id)
    names_cache: dict[str, str] = {}
    cards, seen = [], set()
    cx_ = contexts.load(c.kp)
    here = cx_.wall(cx_.of_message(s.account, s.context)) if (s.account or s.context) else None
    allow = contexts.matcher(c.kp, here, c.split)                   # D-044: known entries of its context only
    for eid in _candidate_ids(c, s):
        if len(cards) >= CANDIDATES_MAX:
            break
        try:
            e = nodes.load_node(c.kp, eid)
        except nodes.NodeNotFound:
            continue
        if e.tombstone or e.id in seen or not allow(e):
            continue
        seen.add(e.id)
        cards.append(_card(c.kp, e, names_cache))
    schema = c.schema
    return {
        "source": {"id": s.id, "channel": s.channel, "received_at": timeutil.iso(s.received_at),
                   "reference_date": reference_date(s),
                   "author": s.author.model_dump(exclude_none=True) if s.author else None,
                   "participants": [p.model_dump(exclude_none=True) for p in s.participants[:20]],
                   "domain": s.classification.domain if s.classification else None,
                   "text": s.text[:TEXT_MAX], "truncated": len(s.text) > TEXT_MAX},
        "thread": _thread(c.cp, s),
        "me": _me(c),
        "candidates": cards,
        "schema": {"entity_types": {n: {"attributes": d.get("attributes", {})}
                                    for n, d in schema.entity_types.items() if not d.get("reserved")},
                   "link_types": {n: {"from": d.get("from", []), "to": d.get("to", []),
                                      "attributes": d.get("attributes", {})} for n, d in schema.link_types.items()},
                   "synonyms": schema.synonyms},
        "guidance": GUIDANCE,
    }


def create_tasks(user_id: str, sources: list[Source]) -> list[LLMTask]:
    """One extract task per kept message (D-030 item 1); left waiting — the caller of triage gets them as
    follow-ups."""
    if not sources:
        return []
    with trace.step("tasks", f"create extract task(s) for {len(sources)} message(s)") as st:
        made = [queue.create(user_id, KIND, build_input(user_id, s), parent_ref={"source_ids": [s.id]})
                for s in sources]
        st["output"] = [{"task_id": t.id, "source": t.parent_ref["source_ids"][0],
                         "candidates": len(t.input["candidates"])} for t in made]
        st["summary"] = f"{len(made)} task(s)"
    return made


# ---------------------------------------------------------------- checks run before a result is accepted
def validate(result: dict, task: LLMTask) -> list[str]:
    """Rejects the whole result (the caller fixes it and resubmits): ids that were not in the input (injection
    guard, check 4.4.1) and refs that point nowhere. Item-level checks (4.4.2–9) drop or fix items instead."""
    errors = []
    cand = {c["id"] for c in task.input["candidates"]}
    me = task.input.get("me")
    known = cand | ({me["id"]} if me else set())
    shown_links = {f["link_id"] for c in task.input["candidates"] for f in c["facts"]}
    refs = set()
    for i, e in enumerate(result["entities"]):
        if e["existing_id"] is not None and e["existing_id"] not in known:
            errors.append(f"entities[{i}].existing_id {e['existing_id']} is not a candidate id")
        bad = [x for x in e["possible_same_as"] if x not in known]
        if bad:
            errors.append(f"entities[{i}].possible_same_as {bad} are not candidate ids")
        if e["ref"] in refs:
            errors.append(f"entities[{i}].ref {e['ref']!r} is used twice")
        refs.add(e["ref"])
    ok = refs | known
    for i, l in enumerate(result["links"]):
        for end in ("from_ref", "to_ref"):
            if l[end] not in ok:
                errors.append(f"links[{i}].{end} {l[end]!r} is neither an entity ref nor a candidate id")
    for i, v in enumerate(result["invalidations"]):
        if v["link_id"] not in shown_links:
            errors.append(f"invalidations[{i}].link_id {v['link_id']} is not a fact shown in candidates")
    shown_series = {s["series_id"] for c in task.input["candidates"] for s in c.get("schedules", [])}
    for i, s in enumerate(result.get("series", [])):
        if s.get("replaces") and s["replaces"] not in shown_series:
            errors.append(f"series[{i}].replaces {s['replaces']} is not a schedule shown in candidates")
        for x in [*s["participants"], *(r for r in (s.get("place_ref"), s.get("context_ref")) if r)]:
            if x not in ok:
                errors.append(f"series[{i}] refers to {x!r}, which is neither an entity ref nor a candidate id")
    for i, ev in enumerate(result["events"]):
        for x in [*ev["participants"], *([ev["context_ref"]] if ev["context_ref"] else []),
                  *([ev["place_ref"]] if ev.get("place_ref") else [])]:
            if x not in ok:
                errors.append(f"events[{i}] refers to {x!r}, which is neither an entity ref nor a candidate id")
    return errors


# ---------------------------------------------------------------- result → proposal
def to_proposal(task: LLMTask, result: dict) -> Proposal:
    sid = task.parent_ref["source_ids"][0]
    me = task.input.get("me")
    ents = []
    used = {r for l in result["links"] for r in (l["from_ref"], l["to_ref"])} | \
        {r for ev in result["events"] for r in [*ev["participants"], ev["context_ref"], ev.get("place_ref")] if r} | \
        {r for s in result.get("series", []) for r in [*s["participants"], s.get("place_ref"), s.get("context_ref")]
         if r}
    referenced = {e["ref"] for e in result["entities"]}
    for e in result["entities"]:
        if e["existing_id"]:
            res = Resolution(decision="match", matched_id=e["existing_id"])
        elif e["possible_same_as"]:
            res = Resolution(decision="merge_candidate", candidates=[(x, 0.0) for x in e["possible_same_as"]],
                             verdict_reason=e["same_as_reason"])
        else:
            res = Resolution(decision="new")
        ents.append(ProposedEntity(ref=e["ref"], type=e["type"], name=e["name"], aliases=e["aliases"],
                                   attributes={a["key"]: a["value"] for a in e["attributes"]}, resolution=res,
                                   attribute_evidence={a["key"]: a["evidence"] for a in e["attributes"]
                                                       if a.get("evidence")}))
    # candidate ids used directly as link ends (without an entities entry) become matches
    cand = {c["id"]: c for c in task.input["candidates"]}
    if me:
        cand.setdefault(me["id"], {"id": me["id"], "type": "person", "name": me["name"]})
    for r in sorted(used - referenced):
        if r in cand:
            ents.append(ProposedEntity(ref=r, type=cand[r]["type"], name=cand[r]["name"],
                                       resolution=Resolution(decision="match", matched_id=r)))
    links = [ProposedLink(from_ref=l["from_ref"], type=l["type"], to_ref=l["to_ref"],
                          attributes={a["key"]: a["value"] for a in l["attributes"]}, valid_from=l["valid_from"],
                          valid_to=l["valid_to"], when_text=l["when_text"], evidence=l["evidence"],
                          confidence=l["confidence"], ended_unknown=bool(l.get("ended"))) for l in result["links"]]
    inv = [Invalidation(link_id=v["link_id"], action=v["action"],
                        at=v["at"] or task.input["source"]["reference_date"]["date"], reason=v["evidence"])
           for v in result["invalidations"]]
    events = [ProposedEvent(kind=ev["kind"], occurred_on=ev["occurred_on"], when_text=ev["when_text"],
                            participants=ev["participants"], context_ref=ev["context_ref"], title=ev.get("title"),
                            status=ev.get("status") or "happened", ends_on=ev.get("ends_on"), at=ev.get("at"),
                            place_ref=ev.get("place_ref"))
              for ev in result["events"] if ev["occurred_on"]]
    series = [ProposedSeries(title=s["title"], kind=s["kind"], rule=s["rule"], participants=s["participants"],
                             place_ref=s.get("place_ref"), context_ref=s.get("context_ref"),
                             valid_from=s.get("valid_from"), when_text=s.get("when_text"), evidence=s["evidence"],
                             replaces=s.get("replaces")) for s in result.get("series", [])]
    conf = min([l.confidence for l in links], default=1.0)
    src = task.input["source"]
    own = src["channel"] == "chat" and (not src.get("author") or (me and src["author"].get("name") == me["name"]))
    flags = (["no_facts"] if not links and not events and not inv else []) + (["owner_note"] if own else [])
    return Proposal(id=uuid7(), kind="extraction", origin="message", source_ids=[sid], entities=ents, links=links,
                    invalidations=inv, proposed_events=events, proposed_series=series, confidence=conf,
                    created_at=timeutil.now_utc(),
                    prompt_version=task.prompt_version, model=task.model, executor=task.executor, flags=flags)


def on_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    return process(user_id, task)


def process(user_id: str, task: LLMTask, origin: str = "message") -> list[LLMTask]:
    """Result → proposal → checks (4.4) → resolution (4.5) → saved → stored by exception (4.6). A duplicate check
    comes back as a follow-up task when needed. Used by the extract task, propose_facts and the learn task."""
    from kb.services.review import save_proposal
    from kb.extract import checks, resolve
    with trace.step("pipeline", "turn the extract result into a proposal", task_id=task.id, origin=origin) as st:
        p = to_proposal(task, task.result).model_copy(update={"origin": origin})
        with trace.step("pipeline", "code checks (dates, quotes, types, directions, invalidations, claims)") as cs:
            p = checks.run(p, task.input, ctx(user_id).schema)
            cs["output"] = [n.model_dump() for n in p.notes]
            cs["summary"] = f"{len(p.notes)} change(s)" if p.notes else "nothing to change"
        with trace.step("entity_match", "is it someone we know? (names, nicknames, meaning)") as rs:
            p, pairs = resolve.resolve(user_id, p)
            rs["output"] = [{"ref": pe.ref, "name": pe.name, "decision": pe.resolution.decision,
                             "matched": pe.resolution.matched_id,
                             "to_check": [i for i, _ in pe.resolution.candidates]} for pe in p.entities]
            rs["summary"] = f"{len(pairs)} pair(s) need a duplicate check"
        save_proposal(user_id, p)
        st["output"] = {"proposal_id": p.id, "duplicate_checks": len(pairs), "entities": len(p.entities),
                        "links": len(p.links), "notes": len(p.notes), "invalidations": len(p.invalidations),
                        "events": len(p.proposed_events)}
        st["summary"] = f"proposal {p.id}: {len(p.links)} facts, {len(p.entities)} entities"
    task.parent_ref["proposal_id"] = p.id
    if pairs:                                     # the extraction waits for the duplicate check (a follow-up task)
        return [resolve.create_task(user_id, p, pairs, task.input["source"]["text"],
                                    task.input["source"]["reference_date"])]
    return after_resolution(user_id, p)


def after_resolution(user_id: str, p: Proposal) -> list[LLMTask]:
    """Everything is resolved: store the ordinary items now and queue each risky one for the owner (review by
    exception, D-015). With auto_confirm.enabled false the whole proposal waits instead."""
    from kb.extract import review_split
    if review_split.enabled():
        review_split.store(user_id, p)
    return []


kinds_mod.register(kinds_mod.Kind(name=KIND, output_schema=OUTPUT_SCHEMA, validate=validate, on_done=on_done))
