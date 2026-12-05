"""What an AI app's key may see and do in one memory (D-057 step 4: contexts follow the key).

An app connected by signing in gets the contexts the owner ticked on the consent page. Its requests carry them
(kb.contexts.key_limit, set by the app's key); this module answers, for one request, whether an entry, a message,
a fact, a review item or an AI task is inside them. Program keys and the web have no limit: everything is "inside".

An app whose ticked contexts cover every context is not limited at all. A limited app is also refused the tools
that do not follow contexts yet (LIMITED_REFUSED); the owner can tick every context to use them.
"""
from kb import contexts
from kb.services.errors import KbError, not_found

# Tools a limited app cannot use yet: whole-memory dumps and feeds, the owner's admin of sources and contexts, and
# changes to items picked by id. They need their own context checks before they can be opened to limited apps.
LIMITED_REFUSED = {
    "export", "feed_read", "recent_traces", "get_trace", "list_answers", "get_answer",
    "delete_node", "delete_source", "same_person", "reextract", "get_proposal", "confirm", "reject",
    "undo_proposal", "decide_claims", "context_change", "sources", "source_change", "sync", "run_connector",
    "schema_propose", "priors_set",
}


def refused(user_id: str, ids, operation_id: str | None) -> KbError | None:
    """The error for an app with these contexts calling a tool it cannot use yet (None when it may: the tool
    follows contexts, or the app's contexts cover every context of this memory)."""
    if operation_id not in LIMITED_REFUSED:
        return None
    from kb.services.context import ctx
    with contexts.key_limit(ids):
        if contexts.reach(contexts.load(ctx(user_id).kp)) is None:
            return None
    return KbError("forbidden", f"{operation_id} is not available to an app limited to some contexts",
                   "the owner can give this app every context (on the Connected apps page) to use it")


class Reach:
    """One request's view of the key's contexts in one memory. All answers are True when there is no limit."""

    def __init__(self, c):
        self.c = c
        self.cx = contexts.load(c.kp)
        self.ok = contexts.reach(self.cx)
        self._me = None
        self._only_outside = None
        self._sources: dict[str, bool] = {}

    @property
    def limited(self) -> bool:
        return self.ok is not None

    def context(self, cid: str | None) -> bool:
        return not self.limited or self.cx.canonical(cid) in self.ok

    def _is_me(self, eid: str) -> bool:
        if self._me is None:
            from kb.store import names
            self._me = {h.id for h in names.lookup(self.c.kp, "me", {"person"}, self.c.split)}
        return eid in self._me

    def entity(self, eid: str, context: str | None) -> bool:
        """An entry (with the context stored on it): the owner's own entry is in every context; others need their
        wall reached and must not be known only from compartments outside the key (or hidden private ones)."""
        if not self.limited or self._is_me(eid):
            return True
        if self.cx.wall(context) not in self.ok:
            return False
        if self._only_outside is None:
            outside = {x.id for x in self.cx.live() if x.parent} - self.ok
            self._only_outside = contexts.private_only(self.c.kp, self.cx, set(), outside)
        return eid not in self._only_outside

    def entity_id(self, eid: str | None) -> bool:
        if not self.limited or not eid:
            return True
        from kb.store import nodes
        try:
            e = nodes.load_node(self.c.kp, eid)
        except Exception:
            return False
        return self.entity(e.id, e.context)

    def source(self, sid: str | None) -> bool:
        """A stored message, by id."""
        if not self.limited or not sid:
            return True
        if sid not in self._sources:
            from kb.content import sources as src_mod
            try:
                s_ = src_mod.load(self.c.cp, sid, include_removed=True)
                self._sources[sid] = contexts.source_reached(self.cx, s_.account, s_.context)
            except (KeyError, OSError, ValueError):
                self._sources[sid] = False
        return self._sources[sid]

    def link(self, l) -> bool:
        """A fact: both ends reached, and learned from at least one message the key reaches (a fact with no
        message behind it, as the owner's own word, needs only its ends)."""
        if not self.limited:
            return True
        if not (self.entity_id(l.from_id) and self.entity_id(l.to_id)):
            return False
        sids = [p.source_id for p in l.provenance if getattr(p, "source_id", None)]
        return not sids or any(self.source(s) for s in sids)

    def task(self, t) -> bool:
        """An AI task: about messages the key reaches, or (with no messages behind it, as ask_memory's own steps)
        made while a limit this key covers was in force. Tasks with neither (made by the web or a program key)
        stay with those."""
        if not self.limited or t.kind == "test.echo":
            return True
        sids = t.parent_ref.get("source_ids") or []
        if sids:
            return all(self.source(s) for s in sids)
        made = t.parent_ref.get("key_contexts")
        return made is not None and all(self.context(c) for c in made)

    def proposal(self, p) -> bool:
        """A review item: the message it came from, else the entries it is about."""
        if not self.limited:
            return True
        if p.kind == "never_store":                   # D-059: the level it is for; everywhere only for every context
            lv = (p.target or {}).get("level")
            return lv != "everywhere" and self.context(lv)
        if p.source_ids:
            return all(self.source(s) for s in p.source_ids)
        ids = [i for i in (p.target or {}).values() if isinstance(i, str)]
        ids += [e.resolution.matched_id for e in p.entities if e.resolution and e.resolution.matched_id]
        return bool(ids) and all(self.entity_id(i) for i in ids)


def check_entries_named(c, *values) -> None:
    """A change naming entries by id (correct): every id that is an entry must be inside the key's contexts; one
    outside reads as not there. Other strings (names, dates, link ids) are left to the change's own checks."""
    r = Reach(c)
    if not r.limited:
        return
    from kb.store import nodes

    def walk(v):
        if isinstance(v, dict):
            for x in v.values():
                yield from walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                yield from walk(x)
        elif isinstance(v, str) and 0 < len(v) <= 64:
            yield v
    for v in dict.fromkeys(walk(list(values))):
        try:
            e = nodes.load_node(c.kp, v, follow_merges=False)
        except Exception:
            continue
        if not r.entity(e.id, e.context):
            raise not_found(f"entity {v}", "use find(name) to look up ids")


def reach(c) -> Reach:
    return Reach(c)


def entity_or_404(c, eid: str, context: str | None, what: str | None = None) -> None:
    """Outside the key reads as not there, so an app cannot learn what lies outside its contexts."""
    if not Reach(c).entity(eid, context):
        raise not_found(what or f"entity {eid}", "use find(name) to look up ids")
