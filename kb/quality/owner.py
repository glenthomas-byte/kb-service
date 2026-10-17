"""The owner's corrections become checks (plan 9.5, D-035 item 5).

When a correction is applied, its test case also gets a check written in names (the same form as the quality sets)
of what must now hold: "Priya Raman -works_at-> Acme | ended, to 2026-11", "Claire.birthday ~ March 15",
"Sam Okafor ≠ Sam Patel". `owner_checks(user)` re-checks every one against the user's memory (no AI); the weekly
`owner_checks` job reports any that no longer hold."""
from collections import Counter
from datetime import date

from kb import timeutil
from kb.quality import checks as checks_mod
from kb.quality.expect import Checks

BUSINESS_TYPES = {"table", "column", "metric", "business_rule", "process", "step", "document"}


def _name(kp, i: str) -> tuple[str, str] | None:
    from kb.store import nodes
    try:
        e = nodes.load_node(kp, i)
        return e.name, e.type
    except (nodes.NodeNotFound, ValueError):
        return None


def _fact(kp, link_id: str, qual: str = "", types: Counter | None = None) -> str | None:
    from kb.extract.apply import _find_link_owner
    owner = _find_link_owner(kp, link_id, [])
    if owner is None:
        return None
    l = next((x for x in owner.links if x.id == link_id), None)
    a, b = (_name(kp, l.from_id) if l else None), (_name(kp, l.to_id) if l else None)
    if not (a and b):
        return None
    if types is not None:
        types.update([a[1], b[1]])
    return f"{a[0]} -{l.type}-> {b[0]}" + (f" | {qual}" if qual else "")


def checks_for(user_id: str, ops, created_link_ids: list[str] = ()) -> tuple[dict, str | None]:
    """(checks in the set file form, domain) for applied correction operations — written after applying them."""
    from kb.correct import changes as ch
    from kb.services.context import ctx
    from kb.store import events as events_mod
    kp = ctx(user_id).kp
    out: dict[str, list] = {}
    types: Counter = Counter()

    def add(kind: str, item):
        if item:
            out.setdefault(kind, []).append(item)

    def node(i):
        n = _name(kp, i)
        if n:
            types[n[1]] += 1
        return n[0] if n else None

    for o in ops:
        if isinstance(o, ch.RetractFact):
            add("facts", _fact(kp, o.link_id, "retracted", types))
        elif isinstance(o, ch.EndFact):                  # a future end: only the date (it is still current today)
            add("facts", _fact(kp, o.link_id, f"to {o.ended}" if o.ended else "ended", types))
        elif isinstance(o, ch.FixDates):
            q = ", ".join(x for x in [f"from {o.valid_from}" if o.valid_from else "",
                                      f"to {o.valid_to}" if o.valid_to else ""] if x)
            add("facts", _fact(kp, o.link_id, q, types))
        elif isinstance(o, ch.ConfirmClaim) and o.link_id:
            add("facts", _fact(kp, o.link_id, "", types))
        elif isinstance(o, ch.SetDetail):
            n = node(o.node_id)
            add("details", f"{n}.{o.key} ~ {o.value}" if n and str(o.value).strip() else None)
        elif isinstance(o, ch.Same):
            a, b = node(o.keep), _name(kp, o.drop)
            from kb.store import nodes
            try:
                dropped = nodes.load_node(kp, o.drop, follow_merges=False).name
            except (nodes.NodeNotFound, ValueError):
                dropped = None
            add("same", [a, dropped] if a and dropped and a != dropped else None)
            del b
        elif isinstance(o, ch.NotSame):
            a, b = node(o.a), node(o.b)
            add("different", [a, b] if a and b and a.lower() != b.lower() else None)
        elif isinstance(o, ch.EventStatus):
            ev = next((e for y in events_mod.years(kp) for e in events_mod.latest(events_mod.read_year(kp, y))
                       if e.id == o.event_id), None)
            who = [node(p) for p in (ev.participants if ev else [])][:2]
            if ev and all(who):
                add("events", f"{ev.occurred_on} {ev.kind} with {', '.join(who)} | {o.status}")
        elif isinstance(o, ch.AddEvent):
            who = [node(p) for p in o.participants][:2]
            if all(who) and who:
                add("events", f"{o.occurred_on} {o.kind} with {', '.join(who)}" +
                    (f" | {o.status}" if getattr(o, "status", None) else ""))
    for lid in created_link_ids:
        add("facts", _fact(kp, lid, "", types))
    biz = sum(v for t, v in types.items() if t in BUSINESS_TYPES)
    domain = None if not types else ("business" if biz * 2 >= sum(types.values()) else "personal")
    return out, domain


def owner_checks(user_id: str, as_of: date | None = None) -> dict:
    """Every correction's check, re-run against the user's memory now."""
    from kb.schema.models import TestCase
    from kb.services.context import ctx
    from kb.store import files
    c = ctx(user_id)
    d = c.kp.record_dir("tests")
    cases = sorted((files.read_json(p, TestCase) for p in d.glob("*.json")) if d.exists() else [],
                   key=lambda t: t.created_at)
    snap = checks_mod.Snapshot.take(user_id, as_of or timeutil.local_date(timeutil.now_utc()))
    results, n = [], 0
    for tc in cases:
        if not tc.checks:
            continue
        n += 1
        said = (tc.expected.get("owner_said") or "")[:80]
        results += checks_mod.run(Checks.model_validate(tc.checks), snap, f"{tc.created_at:%Y-%m-%d} “{said}”",
                                  tc.domain)
    failing = [r for r in results if not r.ok]
    return {"corrections_with_checks": n, "checks": len(results), "holding": len(results) - len(failing),
            "failing": [r.model_dump() for r in failing]}
