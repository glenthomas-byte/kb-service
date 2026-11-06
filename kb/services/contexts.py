"""Contexts (D-044): the parts of the owner's life kept apart — list them, change them, and link the same person
across two of them (kb.contexts holds the rules)."""
from pydantic import BaseModel, Field

from kb import contexts as cx_mod
from kb import timeutil
from kb.ids import uuid7
from kb.schema.models import IdentityLink, PartialDate
from kb.services.context import ctx
from kb.services.errors import KbError

HOW_TO = ("A message's context comes from the account it came through. A new account is placed by a rule (a "
          "company email address or a Slack workspace: a context of its own; anything else: personal) and listed "
          "under to_confirm. Ask the owner once: where it is is right (context_change with that context and the "
          "account), it belongs to another (the same, with the other context), or a new context is part of one "
          "listed (join). Give a new context its name and dates and confirm it. Archive a past job to leave it out "
          "of normal questions.")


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
                      archived=x.archived, confirmed=x.confirmed,
                      joined=[y.id for y in cx.contexts if y.merged_into and cx.canonical(y.id) == x.id])


def list_contexts(user_id: str) -> ContextsOut:
    c = ctx(user_id)
    cx = cx_mod.load(c.kp)
    live = cx.live()
    todo = []
    for a in cx.to_confirm:
        cid = cx.of_source(a)
        todo.append(ToConfirm(account=a, context=cid, new_context=not cx.get(cid).confirmed))
    return ContextsOut(contexts=[_out(cx, x) for x in live], to_confirm=todo)


def change_context(user_id: str, context: str | None, *, new: bool = False, name: str | None = None,
                   confirm: bool | None = None, archived: bool | None = None, accounts: list[str] = (),
                   domains: list[str] = (), from_: PartialDate | None = None, to: PartialDate | None = None,
                   join: str | None = None) -> ContextsOut:
    c = ctx(user_id)
    if not new and not context:
        raise KbError("validation", "say which context to change", "ids are in contexts")
    try:
        x = cx_mod.change(c.kp, context and context.strip().lower(), new=new, name=name, confirm=confirm,
                          archived=archived, accounts=list(accounts), domains=list(domains), from_=from_, to=to,
                          join=join and join.strip().lower())
    except ValueError as e:
        raise KbError("validation", str(e), "ids are in contexts") from None
    if accounts:
        follow_accounts(user_id, accounts, x.id)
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
                where[sid] = cx.of_source(src_mod.load(c.cp, sid).account)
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
        raise KbError("conflict", f"both are in the context {ca!r}", "entries in one context are merged: use merge")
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
