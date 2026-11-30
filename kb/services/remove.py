"""Removing (plan 13.2, D-038 item 2): the owner takes an entry or a message out of memory. It leaves every index at
once; the history and the backups still hold it, so `undo_proposal` brings it back for 14 days (until the backups
that hold it age out and a removed message's text is cut — `purge_removed`). Erasing from history is `kb erase`.

  remove an entry    the entry becomes a tombstone (reason, by, when); every fact on it is withdrawn on both ends;
                     it leaves the name index, vectors and summaries (commit), and its mentions (the knowledge feed)
  remove a message   its text, passages, word-index entries, vectors and mentions go (content commit; the file
                     moves to content/removed/); facts and events it was the only source of are withdrawn; facts
                     with other sources keep the id in their provenance (shown as a removed message)

Each removal is recorded as a correction proposal (flag removed_entry / removed_message) whose outcome says what
changed, so undo can put it back exactly — facts with the status they had."""
from datetime import timedelta

from pydantic import BaseModel, Field

from kb import timeutil
from kb.ids import uuid7
from kb.schema.models import Proposal, Provenance, Status
from kb.services.context import ctx, embedder
from kb.services.errors import KbError, not_found
from kb.store import links as links_mod
from kb.store import nodes
from kb.store.commit import CommitSet

UNDO_DAYS = 14                                  # = how long backups are kept (backup.KEEP)


class RemoveOut(BaseModel):
    proposal_id: str
    removed: str                                # entry | message
    id: str
    withdrawn_link_ids: list[str] = Field(default_factory=list)
    withdrawn_event_ids: list[str] = Field(default_factory=list)
    undo_until: str                             # date: undo_proposal(proposal_id) until then
    notes: list[str] = Field(default_factory=list)


def _record(kind: str, target: dict, outcome: dict, source_ids: list[str], by: str, now) -> Proposal:
    return Proposal(id=uuid7(), kind="correction", origin="user", status="confirmed", source_ids=source_ids,
                    flags=[kind], target=target, outcome=outcome, created_at=now, decided_at=now, decided_by=by)


def _withdraw(links: list, why: str, now) -> tuple[list, list[dict]]:
    pv = Provenance(source_id=uuid7(), recorded_at=now, recorded_by="user", evidence=why[:300])
    out, was = [], []
    for l in links:
        if l.status == Status.retracted:
            continue
        was.append({"link_id": l.id, "status": l.status.value})
        out.append(links_mod.retract(l, now, pv))
    return out, was


def remove_entry(user_id: str, node_id: str, reason: str | None = None, by: str = "user") -> RemoveOut:
    from kb.services.review import _commit
    c = ctx(user_id)
    try:
        e = nodes.load_node(c.kp, node_id, follow_merges=False)
    except nodes.NodeNotFound:
        raise not_found(f"entry {node_id}", "use find to look up ids") from None
    if e.tombstone:
        raise KbError("conflict", f"{e.name} is already removed" + (" (merged)" if e.merged_into else ""),
                      "a removal is undone with undo_proposal")
    now = timeutil.now_utc()
    why = f"removed by the owner: {reason}" if reason else "removed by the owner"
    links, was = _withdraw(e.links, why, now)
    p = _record("removed_entry", {"node_id": e.id, "name": e.name}, {
        "removed_entity_ids": [e.id], "removed_links": was, "reason": reason or ""}, [], by, now)
    gone = e.model_copy(update={"tombstone": True, "updated_at": now, "free_attributes": {
        **e.free_attributes, "_removed": {"at": timeutil.iso(now), "by": by, "reason": reason or "",
                                          "proposal_id": p.id}}})
    _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, entities_upsert=[gone], links_upsert=links,
                         proposals_update=[p], refresh_summaries=True))
    return RemoveOut(proposal_id=p.id, removed="entry", id=e.id, withdrawn_link_ids=[x["link_id"] for x in was],
                     undo_until=(now + timedelta(days=UNDO_DAYS)).date().isoformat(),
                     notes=[f"{e.name} and its {len(was)} fact(s) are out of memory; undo brings them back"])


def remove_source(user_id: str, source_id: str, reason: str | None = None, by: str = "user") -> RemoveOut:
    from kb.content import sources as src_mod
    from kb.content.store import ContentCommitSet, commit_content
    from kb.services.review import _commit
    from kb.store import events as events_mod
    c = ctx(user_id)
    try:
        s = src_mod.load(c.cp, source_id, include_removed=True)
    except KeyError:
        raise not_found(f"message {source_id}", "ask_memory's passages carry message ids") from None
    if s.removed_at is not None:
        raise KbError("conflict", "this message is already removed", "a removal is undone with undo_proposal")
    now = timeutil.now_utc()
    why = f"its message was removed by the owner{': ' + reason if reason else ''}"
    # facts this message was the only source of
    only: dict[str, object] = {}
    for m in s.mentions:
        try:
            e = nodes.load_node(c.kp, m.entity_id)
        except nodes.NodeNotFound:
            continue
        for l in e.links:
            if {pv.source_id for pv in l.provenance} == {source_id} and not l.provenance_dropped:
                only[l.id] = l
    links, was = _withdraw(list(only.values()), why, now)
    # events it was the only source of: withdrawn (undo restores the version kept here)
    events, old_events = [], []
    for y in events_mod.years(c.kp):
        for ev in events_mod.read_year(c.kp, y):
            if ev.provenance.source_id == source_id:
                old_events.append(ev.model_dump(mode="json"))
                events.append(ev.model_copy(update={"status": "withdrawn"}))
    p = _record("removed_message", {"source_id": source_id, "channel": s.channel}, {
        "removed_source_ids": [source_id], "removed_links": was, "events_updated": old_events,
        "reason": reason or ""}, [source_id], by, now)
    _commit(c, CommitSet(user_id=user_id, reason=p.id, by=by, links_upsert=links, events_append=events,
                         proposals_update=[p], refresh_summaries=True))
    commit_content(ContentCommitSet(user_id=user_id, reason=p.id, by="user", sources_put=[
        s.model_copy(update={"removed_at": now})]), embedder=embedder())
    return RemoveOut(proposal_id=p.id, removed="message", id=source_id, withdrawn_link_ids=[x["link_id"] for x in was],
                     withdrawn_event_ids=[e.id for e in events],
                     undo_until=(now + timedelta(days=UNDO_DAYS)).date().isoformat(),
                     notes=[f"the message is out of every search; {len(was)} fact(s) and {len(events)} event(s) that "
                            f"only it supported are withdrawn; undo brings them back"])


def undo_removal(c, p: Proposal, links: dict, ents: dict, now) -> list[str]:
    """Called by undo_proposal for a removal: facts back with the status they had, the entry back, the message
    back into every index. Returns notes."""
    from kb.extract.apply import _find_link_owner
    o, notes = p.outcome or {}, []
    pv = Provenance(source_id=uuid7(), recorded_at=now, recorded_by="user", evidence=f"removal undone: {p.id}")
    for eid in o.get("removed_entity_ids", []):
        try:
            e = nodes.load_node(c.kp, eid, follow_merges=False).model_copy(deep=True)
        except nodes.NodeNotFound:
            continue
        if e.free_attributes.get("_erased"):
            raise KbError("conflict", "this entry was erased; an erasure cannot be undone", None)
        e.tombstone = False
        e.free_attributes = {k: v for k, v in e.free_attributes.items() if k != "_removed"}
        e.updated_at = now
        ents[eid] = e
        notes.append(f"{e.name} is back")
    for x in o.get("removed_links", []):
        l = links.get(x["link_id"])
        if l is None:
            owner = next((e for e in ents.values() if any(k.id == x["link_id"] for k in e.links)), None) or \
                _find_link_owner(c.kp, x["link_id"], list(ents.values()))
            l = next((k for k in owner.links if k.id == x["link_id"]), None) if owner else None
        if l is not None:
            links[l.id] = l.model_copy(update={"status": Status(x["status"]), "expired_at": None,
                                               "provenance": [*l.provenance, pv]})
    if o.get("removed_links"):
        notes.append(f"{len(o['removed_links'])} fact(s) back as they were")
    for sid in o.get("removed_source_ids", []):
        from kb.content import sources as src_mod
        from kb.content.store import ContentCommitSet, commit_content
        try:
            s = src_mod.load(c.cp, sid, include_removed=True)
        except KeyError:
            continue
        if s.removed_at is None:
            continue
        if not s.text:
            raise KbError("conflict", "the removed message's text is no longer kept (after 14 days it is cut)",
                          "it cannot be brought back")
        commit_content(ContentCommitSet(user_id=c.user_id, reason=p.id, by="user", sources_put=[
            s.model_copy(update={"removed_at": None})]), embedder=embedder())
        notes.append("the message is back in every search")
    return notes
