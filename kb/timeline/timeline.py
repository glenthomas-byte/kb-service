"""The timeline (plan 7.5): what happened, is planned or recurs in a period — for a person, place or group and for
some kinds of event — in date order, with counts. Planned events whose date has passed are shown as "was planned,
not confirmed" (D-033 item 1); schedule dates are projected from their rules and marked as such (item 2)."""
from datetime import date, timedelta

from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.extract.dates import date_start
from kb.retrieve import query_plan as qp
from kb.schema import registry
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.store import events as events_mod
from kb.store import nodes
from kb.timeline import rules
from kb.timeline import series as series_mod

DEFAULT_BACK, DEFAULT_AHEAD = 90, 90
MAX_ITEMS = 300


class Item(BaseModel):
    date: str
    at: str | None = None
    kind: str
    title: str | None = None
    status: str                                    # happened | planned | cancelled | scheduled (projected)
    past_plan: bool = False                        # planned, the date has passed, nobody confirmed it
    people: list[str] = Field(default_factory=list)
    place: str | None = None
    context: str | None = None
    event_id: str | None = None
    series_id: str | None = None
    source_id: str | None = None


class TimelineOut(BaseModel):
    since: str
    until: str
    items: list[Item] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)            # happened events per kind
    last_happened: str | None = None                                 # the latest happened event's date
    next_planned: str | None = None                                  # the first planned or scheduled date to come
    notes: list[str] = Field(default_factory=list)


def _entity_ids(c, entity: str | None) -> set[str] | None:
    if not entity:
        return None
    try:
        e = nodes.load_node(c.kp, entity)
        ids = {e.id}
    except (nodes.NodeNotFound, ValueError):
        from kb.services.read import find
        ms = [m for m in find(c.user_id, entity, limit=5).matches if m.method in ("exact", "alias", "segment")]
        if not ms:
            raise KbError("not_found", f"nothing in memory is called {entity!r}", "use find to look up names")
        ids = {m.id for m in ms}
    from kb.retrieve.gather import _merged_away
    return ids | _merged_away(c, ids)


def timeline(user_id: str, since: str | None = None, until: str | None = None, kinds: list[str] | None = None,
             entity: str | None = None, status: list[str] | None = None, schedules: bool = True) -> TimelineOut:
    c = ctx(user_id)
    today = timeutil.local_date(timeutil.now_utc())
    lo = date.fromisoformat(qp.date_bounds(since)[0]) if since and qp.date_bounds(since)[0] else \
        today - timedelta(days=DEFAULT_BACK)
    hi = date.fromisoformat(qp.date_bounds(until)[1]) if until and qp.date_bounds(until)[1] else \
        today + timedelta(days=DEFAULT_AHEAD)
    if lo > hi:
        lo, hi = hi, lo
    want_kinds = None
    out = TimelineOut(since=lo.isoformat(), until=hi.isoformat())
    if kinds:
        want_kinds = set()
        for k in kinds:
            n = registry.event_kind(k, c.schema)
            if n:
                want_kinds.add(n)
            else:
                out.notes.append(f"unknown event kind {k!r} ignored")
    from kb.services import key_reach
    r = key_reach.reach(c)                        # an app's contexts (D-057 step 4)
    ids = _entity_ids(c, entity)
    if r.limited and ids is not None:
        ids = {i for i in ids if r.entity_id(i)}

    def reached(source_ids, people) -> bool:
        return not r.limited or (bool(source_ids) and any(r.source(x) for x in source_ids)
                                 and all(r.entity_id(x) for x in people if x))
    names: dict[str, str] = {}

    def name(i):
        if i and i not in names:
            try:
                names[i] = nodes.load_node(c.kp, i).name
            except nodes.NodeNotFound:
                names[i] = "?"
        return names.get(i) if i else None

    with trace.step("graph", "the timeline", since=out.since, until=out.until, kinds=sorted(want_kinds or []),
                    entity=entity) as st:
        for y in range(lo.year, hi.year + 1):
            for ev in events_mod.read_year(c.kp, str(y)):
                d = date_start(ev.occurred_on)
                if d is None or not (lo <= d <= hi) or (want_kinds and ev.kind not in want_kinds):
                    continue
                if ids is not None and not (ids & set(ev.participants) or ev.context_id in ids or ev.place_id in ids):
                    continue
                if not reached([ev.provenance.source_id], [*ev.participants, ev.context_id, ev.place_id]):
                    continue
                st_ = "planned" if ev.status == "happened" and d > today else ev.status   # cannot have happened yet
                if status and st_ not in status:
                    continue
                out.items.append(Item(date=ev.occurred_on, at=ev.at, kind=ev.kind, title=ev.title, status=st_,
                                      past_plan=ev.status == "planned" and d < today,
                                      people=[name(p) for p in ev.participants], place=name(ev.place_id),
                                      context=name(ev.context_id), event_id=ev.id, series_id=ev.series_id,
                                      source_id=ev.provenance.source_id))
        # dated entries of type "event" linked to the entity asked about (e.g. "Grandpa Walt's 90th", stored as an
        # entry with a date before the timeline existed)
        if ids is not None:
            seen = {x.title for x in out.items}
            for i in list(ids):
                try:
                    e = nodes.load_node(c.kp, i)
                except nodes.NodeNotFound:
                    continue
                for l in e.links:
                    if r.limited and not r.link(l):
                        continue
                    other = l.to_id if l.from_id == e.id else l.from_id
                    try:
                        o = nodes.load_node(c.kp, other)
                    except nodes.NodeNotFound:
                        continue
                    when = o.attributes.get("date") or o.free_attributes.get("date")
                    d = date_start(when) if o.type == "event" and isinstance(when, str) else None
                    if d is None or not (lo <= d <= hi) or o.name in seen:
                        continue
                    if want_kinds and "other" not in want_kinds:
                        continue
                    st_ = "planned" if d > today else "happened"
                    if status and st_ not in status:
                        continue
                    seen.add(o.name)
                    out.items.append(Item(date=when, kind="other", title=o.name, status=st_,
                                          people=[e.name], context=None, event_id=None))
        if schedules and (not status or "scheduled" in status):
            for s in series_mod.all_series(c.kp):
                if s.status != "active" or (want_kinds and s.kind not in want_kinds):
                    continue
                if ids is not None and not (ids & set(s.participants) or s.context_id in ids or s.place_id in ids):
                    continue
                if not reached([p.source_id for p in s.provenance], [*s.participants, s.context_id, s.place_id]):
                    continue
                for d in series_mod.dates(s, max(lo, today), hi):        # schedules project forward only
                    out.items.append(Item(date=d.isoformat(), at=rules.parse(s.rule).at,
                                          kind=s.kind, title=s.title, status="scheduled",
                                          people=[name(p) for p in s.participants], place=name(s.place_id),
                                          context=name(s.context_id), series_id=s.id))
        out.items.sort(key=lambda x: (timeutil.sort_key(x.date), x.at or "", x.title or ""))
        if len(out.items) > MAX_ITEMS:
            out.notes.append(f"{len(out.items)} items; the first {MAX_ITEMS} are given")
            out.items = out.items[:MAX_ITEMS]
        for x in out.items:
            if x.status == "happened":
                out.counts[x.kind] = out.counts.get(x.kind, 0) + 1
                out.last_happened = x.date
        out.next_planned = next((x.date for x in out.items if x.status in ("planned", "scheduled")
                                 and (date_start(x.date) or today) >= today), None)
        st["summary"] = f"{len(out.items)} items · counts {out.counts}"
    return out
