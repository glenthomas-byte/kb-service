"""Checking expectations against a user's memory (plan 9.1, 9.4) — no AI; names, never ids.

A `Snapshot` reads the user's store once (entries, merges, facts, events, proposals); `run(checks, snapshot)` gives
one `Result` per check. Result ids are stable ("note_04 · fact · Claire -related_to-> me | …") so a baseline can
list which ones passed."""
from dataclasses import dataclass, field
from datetime import date

from pydantic import BaseModel

from kb import timeutil
from kb.quality.expect import (Checks, DetailPattern, EntryPattern, EventPattern, FactPattern, Name, SaysPattern)
from kb.schema.models import Entity, Event, Link, Proposal


class Result(BaseModel):
    id: str
    scope: str                  # the message title, question id or correction id
    kind: str                   # entry · no_entry · fact · no_fact · detail · no_detail · says · same · different ·
                                # asks_same · event · nothing · say · not_say · cite · citations · answered
    ok: bool
    detail: str = ""
    domain: str | None = None


@dataclass
class Snapshot:
    user_id: str
    as_of: date
    entities: dict[str, Entity] = field(default_factory=dict)      # every entry, tombstones included
    canon: dict[str, str] = field(default_factory=dict)            # id → the live entry it ended up in
    links: dict[str, Link] = field(default_factory=dict)
    events: list[Event] = field(default_factory=list)
    proposals: list[Proposal] = field(default_factory=list)
    sources: dict[str, str] = field(default_factory=dict)          # message title → source id

    @classmethod
    def take(cls, user_id: str, as_of: date, sources: dict[str, str] | None = None) -> "Snapshot":
        from kb.services.context import ctx
        from kb.services.review import _all_proposals
        from kb.store import events as events_mod
        from kb.store import nodes
        c = ctx(user_id)
        s = cls(user_id=user_id, as_of=as_of, sources=dict(sources or {}))
        for p in nodes.iter_node_paths(c.kp):
            e = nodes._read(p)
            s.entities[e.id] = e
        for i, e in s.entities.items():
            seen, cur = {i}, e
            while cur.merged_into and cur.merged_into in s.entities and cur.merged_into not in seen:
                seen.add(cur.merged_into)
                cur = s.entities[cur.merged_into]
            s.canon[i] = cur.id
        for e in s.entities.values():
            for l in e.links:
                s.links.setdefault(l.id, l)
        s.events = events_mod.latest([ev for y in events_mod.years(c.kp) for ev in events_mod.read_year(c.kp, y)])
        s.proposals = _all_proposals(c)
        return s

    # ------------------------------------------------------------ names
    def live(self) -> list[Entity]:
        return [e for e in self.entities.values() if not e.tombstone]

    @staticmethod
    def _names(e: Entity) -> list[str]:
        return [e.name, *e.aliases]

    def matches(self, e: Entity, n: Name) -> bool:
        if n.text == "*":
            return True
        t = n.text.lower()
        return any((t in x.lower()) if n.contains else (x.lower() == t) for x in self._names(e))

    def resolve(self, n: Name) -> set[str]:
        """The live entries a name points to (a merged-away name points to where it went)."""
        out = {self.canon[e.id] for e in self.entities.values() if self.matches(e, n)}
        return {i for i in out if i in self.entities and not self.entities[i].tombstone}

    def resolve_main(self, n: Name) -> set[str]:
        """Like resolve, but an entry's own name wins over another entry's alias (pair checks: a new "Devin" given
        the alias "Dev" does not make "Dev" mean both)."""
        if n.text == "*" or n.contains:
            return self.resolve(n)
        t = n.text.lower()
        own = {self.canon[e.id] for e in self.entities.values() if e.name.lower() == t}
        own = {i for i in own if i in self.entities and not self.entities[i].tombstone}
        return own or self.resolve(n)

    def text_of(self, e: Entity, key: str | None = None) -> str:
        if key:
            vals = [e.attributes.get(key), e.free_attributes.get(key),
                    *((c.value for c in (e.claims or {}).get(key, [])))]
            return " ".join(str(v) for v in vals if v is not None)
        parts = [*self._names(e), e.summary or ""]
        parts += [f"{k} {v}" for k, v in {**e.free_attributes, **e.attributes}.items() if not k.startswith("_")]
        for k, cs in (e.claims or {}).items():
            parts += [f"{k} {c.value}" for c in cs]
        for l in e.links:                                # details kept on its facts ("works_at … role: logistics")
            if l.status != "retracted":
                parts += [f"{k} {v}" for k, v in (l.attributes or {}).items()]
        return " ".join(str(p) for p in parts)

    # ------------------------------------------------------------ facts
    def _state(self, l: Link) -> set[str]:
        if l.status == "retracted":
            return {"retracted", "any"}
        out = {"stored", "any"}
        if l.status == "proposed":
            out.add("claim")
        started = l.valid_from is None or timeutil.period_start(l.valid_from) <= self.as_of
        ended = (l.valid_to is not None and timeutil.period_start(l.valid_to) <= self.as_of) or \
            (l.ended_by is not None and timeutil.period_start(l.ended_by) <= self.as_of)    # "my old job": ended by then
        if ended or (l.valid_to is not None and not started):
            out.add("ended")
        if started and not ended:
            out.add("current")
        if l.valid_to is not None and "ended_unknown" in (l.attributes or {}):
            out.add("ended")
        return out

    def find_links(self, f: FactPattern) -> list[Link]:
        frm, to = self.resolve(f.frm), self.resolve(f.to)
        out = []
        for l in self.links.values():
            if f.rel != ["*"] and l.type not in f.rel:
                continue
            a, b = self.canon.get(l.from_id, l.from_id), self.canon.get(l.to_id, l.to_id)
            if not ((a in frm and b in to) or (f.either and a in to and b in frm)):
                continue
            if f.status not in self._state(l):
                continue
            if f.valid_from and not (l.valid_from or "").startswith(f.valid_from):
                continue
            if f.valid_to and not (l.valid_to or "").startswith(f.valid_to):
                continue
            attrs = l.attributes or {}
            if any(v.lower() not in (" ".join(map(str, attrs.values())) if k == "*" else str(attrs.get(k, ""))).lower()
                   for k, v in f.attrs.items()):
                continue
            out.append(l)
        return out


def _any(text: str, alternatives: str) -> bool:
    t = text.lower()
    return any(a.strip().lower() in t for a in alternatives.split("|") if a.strip())


def _entry(s: Snapshot, p: EntryPattern) -> list[Entity]:
    return [e for e in s.live() if ("*" in p.types or e.type in p.types) and s.matches(e, p.name)]


def _detail(s: Snapshot, p: DetailPattern) -> list[Entity]:
    ids = s.resolve(p.entry)
    return [s.entities[i] for i in ids if _any(s.text_of(s.entities[i], p.key), p.text)]


def _says(s: Snapshot, p: SaysPattern) -> list[Entity]:
    out = []
    for e in s.live():
        if "*" not in p.types and e.type not in p.types:
            continue
        text = s.text_of(e).lower()
        if all(any(a.lower() in text for a in alts) for alts in p.parts):
            out.append(e)
    return out


def _events(s: Snapshot, p: EventPattern) -> list[Event]:
    who = [s.resolve(n) for n in p.who]
    out = []
    for ev in s.events:
        if not (ev.occurred_on or "").startswith(p.date):
            continue
        if "*" not in p.kinds and ev.kind not in p.kinds:
            continue
        people = {s.canon.get(x, x) for x in ev.participants}
        if not all(ids & people for ids in who):
            continue
        status = "planned" if ev.status == "happened" and timeutil.period_start(ev.occurred_on) > s.as_of \
            else ev.status
        if p.status and status != p.status:
            continue
        out.append(ev)
    return out


def _asked(s: Snapshot, a: set[str], b: set[str]) -> bool:
    for q in s.proposals:
        t = q.target or {}
        if q.kind == "merge" and q.status == "open":
            pair = {s.canon.get(t.get("keep_id"), t.get("keep_id")), s.canon.get(t.get("drop_id"), t.get("drop_id"))}
            if pair & a and pair & b:
                return True
    return False


def _nothing(s: Snapshot, title: str) -> tuple[bool, str]:
    sid = s.sources.get(title)
    if not sid:
        return False, "the message was not stored"
    made = 0
    for q in s.proposals:
        if sid in q.source_ids and q.status in ("auto_applied", "confirmed"):
            o = q.outcome or {}
            made += len(o.get("created_entity_ids", [])) + len(o.get("created_link_ids", [])) \
                + len(o.get("added_attributes", {}) or {}) + len(o.get("created_events", []))
    return made == 0, f"{made} item(s) stored from it" if made else "nothing stored"


def run(checks: Checks, s: Snapshot, scope: str, domain: str | None = None) -> list[Result]:
    out: list[Result] = []

    def add(kind: str, text: str, ok: bool, detail: str = ""):
        out.append(Result(id=f"{scope} · {kind} · {text}", scope=scope, kind=kind, ok=ok, detail=detail,
                          domain=domain))

    names = lambda es: ", ".join(sorted(f"{e.type}:{e.name}" for e in es))[:200]
    for p in checks.entries:
        m = _entry(s, p)
        add("entry", f"{'|'.join(p.types)}: {p.name}", bool(m), names(m) or "no such entry")
    for p in checks.no_entries:
        m = _entry(s, p)
        add("no_entry", f"{'|'.join(p.types)}: {p.name}", not m, names(m) or "none, as expected")
    for f in checks.facts:
        m = s.find_links(f)
        near = [] if m else s.find_links(f.model_copy(update={"status": "any", "valid_from": None, "valid_to": None,
                                                              "attrs": {}}))
        add("fact", f.text, bool(m), f"{len(m)} found" if m else
            ("similar facts differ: " + "; ".join(f"{l.status} {l.valid_from or ''}..{l.valid_to or ''}"
                                                  f"{' ended by ' + l.ended_by if l.ended_by else ''} "
                                                  f"{l.attributes or ''}" for l in near[:3]) if near else "not found"))
    for f in checks.no_facts:
        m = s.find_links(f)
        add("no_fact", f.text, not m, f"{len(m)} found" if m else "none, as expected")
    for f in checks.waits:
        links = s.find_links(f.model_copy(update={"status": "any"}))
        ids = {l.id for l in links}
        done = [l for l in links if l.status == "retracted"]
        asked = [q for q in s.proposals if q.status == "open" and any(i.link_id in ids for i in q.invalidations)]
        add("waits", f.text, bool(done or asked), "withdrawn" if done else ("waits for the owner" if asked else
                                                                          ("not asked" if links else "no such fact")))
    for p in checks.details:
        m = _detail(s, p)
        add("detail", f"{p.entry}{'.' + p.key if p.key else ''} ~ {p.text}", bool(m),
            names(m) if m else ("entry not found" if not s.resolve(p.entry) else "entry found, text not"))
    for p in checks.no_details:
        m = _detail(s, p)
        add("no_detail", f"{p.entry}{'.' + p.key if p.key else ''} ~ {p.text}", not m, names(m) or "none")
    for p in checks.says:
        m = _says(s, p)
        add("says", p.text, bool(m), names(m) or "no entry says this")
    for a, b in checks.same:
        ia, ib = s.resolve_main(a), s.resolve_main(b)
        add("same", f"{a} = {b}", bool(ia & ib), "one entry" if ia & ib else f"{len(ia)} vs {len(ib)} entries, apart")
    for a, b in checks.different:
        ia, ib = s.resolve_main(a), s.resolve_main(b)
        ok = bool(ia) and bool(ib) and not (ia & ib)
        add("different", f"{a} ≠ {b}", ok, "kept apart" if ok else ("merged" if ia & ib else "one is missing"))
    for a, b in checks.asks_same:
        ia, ib = s.resolve_main(a), s.resolve_main(b)
        if ia & ib:
            add("asks_same", f"{a} ~ {b}", False, "merged without asking")
        else:
            asked = bool(ia) and bool(ib) and _asked(s, ia, ib)
            add("asks_same", f"{a} ~ {b}", asked, "the owner is asked" if asked else
                ("one is missing" if not (ia and ib) else "kept apart, nobody asked"))
    for p in checks.events:
        m = _events(s, p)
        text = f"{p.date} {'|'.join(p.kinds)} with {', '.join(map(str, p.who))}" + (f" | {p.status}" if p.status else "")
        add("event", text, bool(m), ", ".join(f"{e.occurred_on} {e.kind} {e.status}" for e in m[:3]) or "not found")
    if checks.nothing:
        ok, why = _nothing(s, scope)
        add("nothing", "stores nothing", ok, why)
    return out
