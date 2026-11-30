"""Stage 3 — gather facts (plan 5.4): from the resolved entries only, the facts that answer the breakdown, each kept
or excluded with a reason (the reasons go to the trace and to `excluded_facts`).

  retracted                       → never true: excluded (always)
  relation ≠ ask.relation         → excluded; when that leaves none, any relation is kept and a note says so
  outside constraints.time        → a fact counts if it COULD have been true in the period (partial dates: whole
                                     month / year; unknown start or end: open)
  as_of                           → recorded and not withdrawn by then, and could have been true on that day
  status current / ended          → relative to as_of (or today)
  claims (status proposed)        → kept, marked unconfirmed

The user's own entry ("me") contributes only facts that touch the other things asked about, unless the question
is about the user alone. Context things (a group, place or topic) contribute only facts that touch a main thing.
Encounters in the period come from the event store by year."""
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.retrieve import query_plan as qp
from kb.retrieve.resolve import Resolved
from kb.schema.models import Link, Status
from kb.services.context import ctx
from kb.store import events as events_mod
from kb.store import links as links_mod
from kb.store import nodes

MAX_FACTS, MAX_ENCOUNTERS, MAX_THINGS = 60, 30, 20
NO_WINDOW_YEARS = 3              # encounters without a period: the last few years


class Thing(BaseModel):
    id: str
    name: str
    type: str
    aliases: list[str] = Field(default_factory=list)
    details: dict = Field(default_factory=dict)
    unconfirmed_details: dict[str, list] = Field(default_factory=dict)
    summary: str = ""
    role: str = "other"          # subject | object | context | possibly_same | other (an end of a kept fact)
    possibly_same_as: str | None = None


class Fact(BaseModel):
    id: str
    text: str                    # "Dev works_at Freight company (role: logistics) 2024 → 2026-07"
    type: str
    from_id: str
    to_id: str
    attributes: dict = Field(default_factory=dict)
    valid_from: str | None = None
    valid_to: str | None = None
    status: str                  # confirmed | unconfirmed (a claim) | disputed
    ended: bool = False
    planned: bool = False        # starts after the reference date
    source_ids: list[str] = Field(default_factory=list)
    evidence: str | None = None
    from_disputed_message: bool = False   # a message that had a fact the owner said was never true (D-032)
    inferred_from: list[str] = Field(default_factory=list)   # status inferred: the facts it was worked out from
    rule: str | None = None               # the prior that worked it out (Phase 14, kb/schema/priors.json)


class Encounter(BaseModel):
    """An event in the period (any kind, Phase 7)."""
    id: str
    occurred_on: str
    people: list[str]
    context: str | None = None
    source_id: str | None = None
    kind: str = "encounter"
    title: str | None = None
    status: str = "happened"                       # happened | planned | cancelled
    past_plan: bool = False                        # planned, the date passed, not confirmed (D-033 item 1)
    place: str | None = None


class Schedule(BaseModel):
    """A recurring schedule of the things asked about, with its next dates (Phase 7.3)."""
    id: str
    title: str
    kind: str
    rule: str
    valid_from: str | None = None
    valid_to: str | None = None
    next_dates: list[str] = Field(default_factory=list)


class Gathered(BaseModel):
    things: list[Thing] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    encounters: list[Encounter] = Field(default_factory=list)
    schedules: list[Schedule] = Field(default_factory=list)
    excluded_facts: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)


def _merged_away(c, ids: set[str]) -> set[str]:
    """Ids merged into these entries (confirmed same_as identity links, written by merge)."""
    from kb.schema.models import IdentityLink
    from kb.store import files
    d = c.kp.record_dir("identity_links")
    out = set()
    for p in d.glob("*.json") if d.exists() else []:
        il = files.read_json(p, IdentityLink)
        if il.relation == "same_as" and il.status == "confirmed":
            if il.a_id in ids:
                out.add(il.b_id)
            elif il.b_id in ids:
                out.add(il.a_id)
    return out - ids


def _ref_day(plan: qp.QueryPlan) -> str:
    return qp.date_bounds(plan.constraints.as_of)[1] if plan.constraints.as_of else timeutil.now_utc().date().isoformat()


def _ended(valid_to: str | None, ref: str, ended_by: str | None = None) -> bool:
    """Ended once its end period has begun: 'quit in October' has ended on 17 October; 'leaves in November' has
    not (evaluation 6.C4). `ended_by` (end unknown, at the latest then — D-033) counts the same way."""
    return any(bool(v) and (qp.date_bounds(v)[0] or "9999") <= ref for v in (valid_to, ended_by))


def _why_not(l: Link, plan: qp.QueryPlan, wide: bool, ignore_relation: bool = False) -> str | None:
    if l.status == Status.retracted:
        return "never true (retracted)"
    if wide:
        return None
    c = plan.constraints
    if plan.ask.relation and not ignore_relation and l.type != plan.ask.relation:
        return f"not {plan.ask.relation}"
    lo, hi = qp.window_bounds(c.time)
    if (lo or hi) and not qp.could_overlap(l.valid_from, l.valid_to or l.ended_by, lo, hi):
        return "outside the period"
    if c.as_of:
        day_lo, day_hi = qp.date_bounds(c.as_of)
        end_of_day = datetime.fromisoformat(day_hi).replace(hour=23, minute=59, tzinfo=timezone.utc)
        if not links_mod.is_believed(l, end_of_day):
            return f"not yet known on {c.as_of}"
        if not qp.could_overlap(l.valid_from, l.valid_to or l.ended_by, day_lo, day_hi):
            return f"not true on {c.as_of}"
    ended = _ended(l.valid_to, _ref_day(plan), l.ended_by)
    if c.status == "current" and ended:
        return "ended (asked for current)"
    if c.status == "ended" and not ended:
        return "still current (asked for ended)"
    return None


def _fact(l: Link, names: dict[str, str], ref: str) -> Fact:
    attrs = ", ".join(f"{k}: {v}" for k, v in l.attributes.items())
    when = f" {l.valid_from or '…'} → {l.valid_to or '…'}" if (l.valid_from or l.valid_to) else ""
    if l.ended_by and not l.valid_to:
        when += f" (ended by {l.ended_by}, exact end unknown)"
    status = {"proposed": "unconfirmed", "disputed": "disputed"}.get(l.status.value, "confirmed")
    text = f"{names.get(l.from_id, '?')} {l.type} {names.get(l.to_id, '?')}" + (f" ({attrs})" if attrs else "") + when
    return Fact(id=l.id, text=text + ("" if status == "confirmed" else f" [{status}]"), type=l.type,
                from_id=l.from_id, to_id=l.to_id, attributes=l.attributes, valid_from=l.valid_from,
                valid_to=l.valid_to, status=status,
                ended=_ended(l.valid_to, ref, l.ended_by),
                planned=bool(l.valid_from) and (qp.date_bounds(l.valid_from)[0] or "") > ref,
                source_ids=list(dict.fromkeys(p.source_id for p in l.provenance)),
                evidence=next((p.evidence for p in l.provenance if p.evidence), None))


def _thing(e, role: str, possibly_same_as: str | None = None) -> Thing:
    details = {k: v for k, v in {**e.free_attributes, **e.attributes}.items() if not str(k).startswith("_")}
    return Thing(id=e.id, name=e.name, type=e.type, aliases=e.aliases, details=details,
                 unconfirmed_details={k: [c.value for c in v] for k, v in (e.claims or {}).items()},
                 summary=e.summary, role=role, possibly_same_as=possibly_same_as)


def gather(user_id: str, plan: qp.QueryPlan, resolved: list[Resolved], wide: bool = False, scope=None) -> Gathered:
    """scope (kb.contexts.Scope): meetings, calls and schedules only from messages in it — a person linked across
    contexts (same_person) brings only the ones of the contexts searched."""
    c = ctx(user_id)
    seen_src: dict[str, bool] = {}

    def from_scope(sid: str | None) -> bool:
        if scope is None or not scope.narrows or not sid:
            return True
        if sid not in seen_src:
            from kb.content import sources as src_mod
            try:
                s_ = src_mod.load(c.cp, sid, include_removed=True)
                acct, filed = s_.account, s_.context
            except (KeyError, OSError, ValueError):
                acct = filed = None
            seen_src[sid] = scope.source_ok(acct, filed)
        return seen_src[sid]
    out = Gathered()
    ref = _ref_day(plan)
    with trace.step("graph", "facts about the things asked about, filtered by the breakdown" + (" (wide)" if wide else ""),
                    relation=plan.ask.relation, period=qp.to_dict(plan)["constraints"]["time"],
                    as_of=plan.constraints.as_of, status=plan.constraints.status) as st:
        roles: dict[str, tuple[str, str | None]] = {}
        me_id = None
        for r in resolved:
            for m in r.matches:
                role = "possibly_same" if m.method == "possibly_same" else r.role
                roles.setdefault(m.id, (role, m.possibly_same_as))
                if m.method == "me":
                    me_id = m.id
        main = {i for i, (role, _) in roles.items() if role in ("subject", "object", "possibly_same")}
        context = {i for i, (role, _) in roles.items() if role == "context"} - main
        if not main - {me_id} and context:
            out.notes.append("nothing named as the subject: the context things are used as subjects")
            main, context = main | context, set()
        loaded = {}
        for i in main | context:
            try:
                loaded[i] = nodes.load_node(c.kp, i)
            except nodes.NodeNotFound:
                pass
        alone = not (main - {me_id})

        def collect(ignore_relation: bool) -> tuple[dict[str, Link], dict[str, int]]:
            kept, excluded = {}, {}
            for i in main:
                e = loaded.get(i)
                for l in e.links if e else []:
                    other = l.to_id if l.from_id == i else l.from_id
                    if i == me_id and not alone and other not in main | context:
                        continue                           # the user's own facts only where they meet the question
                    why = _why_not(l, plan, wide, ignore_relation)
                    if why:
                        excluded[why] = excluded.get(why, 0) + 1
                    else:
                        kept[l.id] = l
            for i in context:
                e = loaded.get(i)
                for l in e.links if e else []:
                    if {l.from_id, l.to_id} & main and not _why_not(l, plan, wide, ignore_relation):
                        kept[l.id] = l
            return kept, excluded

        kept, excluded = collect(False)
        if plan.ask.relation and not wide and not any(l.type == plan.ask.relation for l in kept.values()):
            out.notes.append(f"no '{plan.ask.relation}' facts: facts of any relation kept instead")
            kept, excluded = collect(True)
        links = sorted(kept.values(), key=lambda l: (l.valid_from or "", l.type, l.id))[:MAX_FACTS]
        if len(kept) > MAX_FACTS:
            out.notes.append(f"{len(kept)} facts matched; the first {MAX_FACTS} are given")
        names = {i: e.name for i, e in loaded.items()}
        ends = [x for l in links for x in (l.from_id, l.to_id) if x not in names]
        for i in dict.fromkeys(ends):
            try:
                o = nodes.load_node(c.kp, i)
                names[i] = o.name
                loaded.setdefault(i, o)
            except nodes.NodeNotFound:
                names[i] = "?"
        from kb.content import disputed as disputed_mod
        bad = disputed_mod.sources(c.cp)
        out.facts = [_fact(l, names, ref) for l in links]
        for f in out.facts:
            f.from_disputed_message = bool(bad & set(f.source_ids))
        from kb.schema import priors                       # Phase 14: worked out now, never stored
        inferred, why = priors.infer(c, out.facts, main, loaded, names, ref)
        if plan.ask.relation and not wide:
            inferred = [f for f in inferred if f.type == plan.ask.relation]
        out.facts += inferred
        out.notes += why
        out.excluded_facts = excluded
        order = [*main, *context, *(x for x in dict.fromkeys(ends))]
        for i in order[:MAX_THINGS]:
            e = loaded.get(i)
            if e is None:
                continue
            role, same = roles.get(i, ("other", None))
            out.things.append(_thing(e, role, same))      # the ends of kept facts are listed with their details

        # encounters in the period (or the last few years)
        lo, hi = qp.window_bounds(plan.constraints.time) if not wide else (None, None)
        this_year = int(ref[:4])
        years = range(int(lo[:4]), int(hi[:4]) + 1) if lo and hi else \
            range(this_year - NO_WINDOW_YEARS + 1, this_year + 2)              # next year: plans
        people = (main | context) - ({me_id} if not alone else set())   # the user is in all their encounters
        people |= _merged_away(c, people)                                 # Devin's encounters are Dev's now
        evs, left_out = [], {"meetings": 0, "schedules": 0}          # in another context than the one searched
        for y in years:
            for ev in events_mod.read_year(c.kp, str(y)):
                if plan.constraints.event_kinds and ev.kind not in plan.constraints.event_kinds:
                    continue
                if (people & set(ev.participants) or ev.context_id in people or ev.place_id in people) \
                        and (not lo or ev.occurred_on >= lo[:len(ev.occurred_on)]) \
                        and (not hi or ev.occurred_on[:len(hi)] <= hi):
                    if from_scope(ev.provenance.source_id):
                        evs.append(ev)
                    else:
                        left_out["meetings"] += 1
        evs = sorted(evs, key=lambda ev: timeutil.sort_key(ev.occurred_on))[-MAX_ENCOUNTERS:]
        for ev in evs:
            for i in [*ev.participants, ev.context_id, ev.place_id]:
                if i and i not in names:
                    try:
                        names[i] = nodes.load_node(c.kp, i).name
                    except nodes.NodeNotFound:
                        names[i] = "?"
        from kb.extract.dates import date_start
        today_d = timeutil.local_date(timeutil.now_utc())

        def status_of(ev):
            d = date_start(ev.occurred_on)
            return "planned" if ev.status == "happened" and d and d > today_d else ev.status
        out.encounters = [Encounter(id=ev.id, occurred_on=ev.occurred_on, people=[names[p] for p in ev.participants],
                                    context=names.get(ev.context_id) if ev.context_id else None,
                                    source_id=ev.provenance.source_id, kind=ev.kind, title=ev.title,
                                    status=status_of(ev),
                                    past_plan=status_of(ev) == "planned" and (date_start(ev.occurred_on) or today_d)
                                    < today_d,
                                    place=names.get(ev.place_id) if ev.place_id else None) for ev in evs]
        # recurring schedules of the things asked about, with their next dates
        from datetime import date as _date, timedelta as _td
        from kb.timeline import series as series_mod
        s_lo = _date.fromisoformat(lo) if lo else today_d
        s_hi = _date.fromisoformat(hi) if hi else today_d + _td(days=120)
        for s in series_mod.involving(c.kp, people | (main | context), include_ended=bool(lo)):
            if plan.constraints.event_kinds and s.kind not in plan.constraints.event_kinds:
                continue
            if s.provenance and not any(from_scope(p.source_id) for p in s.provenance):
                left_out["schedules"] += 1
                continue
            nxt = [d.isoformat() for d in series_mod.dates(s, max(s_lo, today_d) if not lo else s_lo, s_hi)][:4]
            out.schedules.append(Schedule(id=s.id, title=s.title, kind=s.kind, rule=s.rule, valid_from=s.valid_from,
                                          valid_to=s.valid_to, next_dates=nxt))
        for n in out.notes:
            trace.note(n)
        st["details"] = {"facts": [{"id": f.id, "text": f.text, "status": f.status,
                                    **({"inferred_from": f.inferred_from} if f.inferred_from else {})}
                                   for f in out.facts[:30]],
                         "excluded": excluded, "people_for_meetings": len(people),
                         "schedules": [{"id": s.id, "title": s.title, "next": s.next_dates} for s in out.schedules],
                         "left_out_other_context": left_out}
        st["output"] = {"kept": [f.text for f in out.facts], "excluded": excluded,
                        "encounters": [f"{x.occurred_on}: {', '.join(x.people)}" for x in out.encounters]}
        st["summary"] = (f"{len(out.facts)} facts kept · excluded: "
                         + (", ".join(f"{n} {why}" for why, n in excluded.items()) or "none")
                         + f" · {len(out.encounters)} encounters")
    return out
