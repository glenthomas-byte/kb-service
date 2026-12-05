"""Contexts (D-044): the parts of the owner's life kept apart — list them, change them, and link the same person
across two of them (kb.contexts holds the rules)."""
from pydantic import BaseModel, Field

from kb import contexts as cx_mod
from kb import timeutil
from kb.ids import uuid7
from kb.schema.models import IdentityLink, PartialDate
from kb.services.context import ctx
from kb.services.errors import KbError

HOW_TO = ("Contexts are the parts of the owner's life kept apart (home, a job, a private matter); only the owner "
          "creates them (D-055). Each connector belongs to one, and what it brings is filed there; anything that "
          "does not say where it belongs is sent back so the owner is asked. A private context is left out unless "
          "named. Joining one into another moves its messages and entries; one with nothing in it can be removed. "
          "to_confirm lists accounts placed by the older rule, for the owner to confirm or move.")


class ContextOut(BaseModel):
    id: str
    name: str
    default: bool = False
    permanent: bool = False
    accounts: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    from_: str | None = Field(None, serialization_alias="from")
    to: str | None = None
    archived: bool = False
    private: bool = False
    parent: str | None = None                                 # a compartment of this context (D-056)
    confirmed: bool = True
    joined: list[str] = Field(default_factory=list)           # ids joined into this one


class ToConfirm(BaseModel):
    account: str
    context: str                                              # where the rule put it
    new_context: bool = False                                 # a context made for it


class ContextsOut(BaseModel):
    contexts: list[ContextOut]
    to_confirm: list[ToConfirm] = Field(default_factory=list)   # new accounts: ask the owner once
    how_to: str = HOW_TO


def _out(cx: cx_mod.Contexts, x: cx_mod.Context) -> ContextOut:
    return ContextOut(id=x.id, name=x.name, default=x.id == cx.default, permanent=x.permanent,
                      accounts=sorted(a for y in cx.contexts if cx.canonical(y.id) == x.id for a in y.accounts),
                      domains=x.domains, from_=str(x.from_) if x.from_ else None, to=str(x.to) if x.to else None,
                      archived=x.archived, private=x.private, parent=x.parent, confirmed=x.confirmed,
                      joined=[y.id for y in cx.contexts if y.merged_into and cx.canonical(y.id) == x.id])


def list_contexts(user_id: str) -> ContextsOut:
    c = ctx(user_id)
    cx = cx_mod.load(c.kp)
    live = [x for x in cx.live() if cx_mod.reaches(cx, x.id)]      # an app sees only its own (D-057 step 4)
    todo = []
    for a in cx.to_confirm:
        cid = cx.of_source(a)
        if not cx_mod.reaches(cx, cid):
            continue
        todo.append(ToConfirm(account=a, context=cid, new_context=not cx.get(cid).confirmed))
    return ContextsOut(contexts=[_out(cx, x) for x in live], to_confirm=todo)


def change_context(user_id: str, context: str | None, *, new: bool = False, name: str | None = None,
                   confirm: bool | None = None, archived: bool | None = None, accounts: list[str] = (),
                   domains: list[str] = (), from_: PartialDate | None = None, to: PartialDate | None = None,
                   join: str | None = None, private: bool | None = None, remove: bool = False,
                   parent: str | None = None) -> ContextsOut:
    c = ctx(user_id)
    if not new and not context:
        raise KbError("validation", "say which context to change", "ids are in contexts")
    try:
        x = cx_mod.change(c.kp, context and context.strip().lower(), new=new, name=name, confirm=confirm,
                          archived=archived, accounts=list(accounts), domains=list(domains), from_=from_, to=to,
                          join=join and join.strip().lower(), private=private, remove=remove, parent=parent)
    except ValueError as e:
        raise KbError("validation", str(e), "ids are in contexts") from None
    if accounts:
        follow_accounts(user_id, accounts, x.id)
    if join:                                         # entries kept apart until now may be the same thing
        flag_duplicates(user_id, x.merged_into or join)
    return list_contexts(user_id)


def follow_accounts(user_id: str, accounts: list[str], cid: str, by: str = "user") -> list[str]:
    """Accounts moved to context `cid`: entries that appear only in messages now in `cid` move with them (D-046
    item 4). An entry also seen elsewhere — another account, the owner's own note — stays where it is, as does
    the owner's entry and one whose older sources were trimmed (where they came from is not known). Returns the
    ids moved."""
    from kb.content import mentions as mentions_mod
    from kb.content import sources as src_mod
    from kb.content import store as content_store
    from kb.services.review import _commit
    from kb.store import names, nodes
    from kb.store.commit import CommitSet
    c = ctx(user_id)
    cx = cx_mod.load(c.kp)
    cid = cx.canonical(cid)
    keys = [a.strip().lower() for a in accounts]
    words = content_store.text_index(c.cp)
    moved_sources = {h.source_id for h in words.search(None, accounts=keys, limit=max(words.count(), 1))}
    where: dict[str, str] = {}                                  # source id → its context now

    def ctx_of(sid: str) -> str | None:
        if sid not in where:
            try:
                s_ = src_mod.load(c.cp, sid)
                where[sid] = cx.wall(cx.of_message(s_.account, s_.context))
            except (KeyError, OSError, ValueError):
                where[sid] = None                               # removed: no longer counts
        return where[sid]

    candidates = []
    for sid in sorted(moved_sources):
        where[sid] = cid
        try:
            candidates += [m.entity_id for m in src_mod.load(c.cp, sid).mentions]
        except (KeyError, OSError, ValueError):
            continue
    if moved_sources:                       # entries learned from them (a new person with no link is not a mention)
        from kb.store import files
        for path in nodes.iter_node_paths(c.kp):
            raw = files.read_json(path)
            if any(p.get("source_id") in moved_sources for p in raw.get("provenance", [])):
                candidates.append(raw["id"])
    me = {h.id for h in names.lookup(c.kp, "me", {"person"})}
    now, out = timeutil.now_utc(), []
    for eid in dict.fromkeys(candidates):
        try:
            e = nodes.load_node(c.kp, eid)
        except nodes.NodeNotFound:
            continue
        if e.tombstone or e.id in me or e.provenance_dropped or cx_mod.entity_context(cx, e) == cid:
            continue
        seen = {r["source_id"] for r in mentions_mod.sources(c.cp, e.id)} | {p.source_id for p in e.provenance}
        seen |= {a.source_id for cl in (e.claims or {}).values() for a in cl}
        if all(ctx_of(s) in (cid, None) for s in seen):
            out.append(e.model_copy(update={"context": cx_mod.stored(cx, cid), "updated_at": now}))
    if out:
        _commit(c, CommitSet(user_id=user_id, reason=f"context {cid}: entries follow {', '.join(keys)}", by=by,
                             entities_upsert=out))
    return [e.id for e in out]


class SamePersonOut(BaseModel):
    identity_link_id: str
    contexts: list[str]


def same_person(user_id: str, a_id: str, b_id: str, reason: str | None = None, by: str = "user") -> SamePersonOut:
    """Two entries in different contexts are the same person (or organisation): linked, never merged (D-044 item
    3). Questions about one also bring the other's meetings and calls; each keeps its own facts. A possible
    duplicate waiting between them is settled by this."""
    from kb.services.review import _commit, _identity_links, _node, _open_proposals
    from kb.store.commit import CommitSet
    c = ctx(user_id)
    a, b = _node(c, a_id), _node(c, b_id)
    if a.id == b.id:
        raise KbError("validation", "the two ids are the same entry")
    for e in (a, b):
        if e.tombstone:
            raise KbError("conflict", f"entity {e.id} is merged or deleted")
    if a.type != b.type:
        raise KbError("conflict", f"a {a.type} and a {b.type} cannot be the same")
    cx = cx_mod.load(c.kp)
    ca, cb = cx_mod.entity_context(cx, a), cx_mod.entity_context(cx, b)
    if ca == cb:
        raise KbError("conflict", f"both are in the context {ca!r}", "entries in one context are merged: use correct (same)")
    now = timeutil.now_utc()
    old = [x for x in _identity_links(c) if {x.a_id, x.b_id} == {a.id, b.id}]
    if any(x.relation == "same_as" and x.status == "confirmed" for x in old):
        x = next(x for x in old if x.relation == "same_as" and x.status == "confirmed")
        return SamePersonOut(identity_link_id=x.id, contexts=[ca, cb])
    settled = [x.model_copy(update={"status": "rejected", "decided_at": now}) for x in old
               if x.status == "suspected" or x.relation == "not_same_as"]
    il = IdentityLink(id=uuid7(), a_id=a.id, b_id=b.id, relation="same_as", confidence=1.0, status="confirmed",
                      reason=(reason or f"the same, in {ca} and {cb}")[:300], created_at=now, decided_at=now)
    waiting = [q.model_copy(update={"status": "superseded", "decided_at": now, "decided_by": by,
                                    "outcome": {"same_person": il.id}})
               for q in _open_proposals(c) if q.kind == "merge" and q.target
               and {q.target.get("keep_id"), q.target.get("drop_id")} == {a.id, b.id}]
    _commit(c, CommitSet(user_id=user_id, reason=il.id, by=by, identity_links_upsert=[il, *settled],
                         proposals_update=waiting))
    return SamePersonOut(identity_link_id=il.id, contexts=[ca, cb])


# ---------------------------------------------------------------- duplicates after a join (D-055 item 7)
def flag_duplicates(user_id: str, cid: str) -> int:
    """After contexts are joined, entries that were kept apart may be the same thing: two entries of one type in
    `cid` whose names match (a name or nickname, or the last part of a dotted name: vw_x = main.foundational.vw_x)
    go on the owner's review list as possible duplicates. Nothing is merged; pairs already open or decided "not the
    same" are skipped. Returns how many were raised."""
    from kb.schema.models import Proposal
    from kb.store.commit import CommitSet
    from kb.services.review import _commit, _identity_links, _open_proposals
    from kb.store import entries, names
    c = ctx(user_id)
    cx = cx_mod.load(c.kp)
    want = cx.canonical(cid)
    rows = {i: r for i, r in entries.read(c.kp).items() if cx.canonical(r.get("context")) == want}
    by_key: dict[tuple[str, str], list[str]] = {}
    for i, r in rows.items():
        keys = {names.name_key(n) for n in [r["name"], *r.get("aliases", [])] if n}
        keys |= {k.rsplit(".", 1)[-1] for k in list(keys) if "." in k.strip(".")}
        for k in keys:
            if k:
                by_key.setdefault((r["type"], k), []).append(i)
    known = {frozenset((p.target or {}).get(x) for x in ("keep_id", "drop_id")) for p in _open_proposals(c)
             if p.kind == "merge"}
    known |= {frozenset((x.a_id, x.b_id)) for x in _identity_links(c) if x.relation == "not_same_as"}
    now = timeutil.now_utc()
    made, seen = [], set()
    for (type_, key), ids in sorted(by_key.items()):
        ids = sorted(set(ids))
        for a, b in ((ids[0], x) for x in ids[1:]):
            pair = frozenset((a, b))
            if pair in seen or pair in known:
                continue
            seen.add(pair)
            keep, drop = sorted((a, b), key=lambda i: (-rows[i].get("facts", 0), i))
            made.append(Proposal(id=uuid7(), kind="merge", origin="job", created_at=now, source_ids=[],
                                 target={"keep_id": keep, "drop_id": drop,
                                         "reason": f"the same name ({key!r}) in {want} after contexts were joined"},
                                 flags=["merge_candidate"]))
    if made:
        _commit(c, CommitSet(user_id=user_id, reason=f"contexts joined into {want}: possible duplicates",
                             by="job", proposals_update=made))
    return len(made)
