"""Review by exception (plan 4.6, D-015, D-030): ordinary items are stored at once; each risky item becomes its own
pending proposal linked to the extraction (`parent_id`), so the rest is never held back.

  stored now                                         waits for the owner (one proposal each)
  ordinary facts, new entries, encounters            —
  uncertain / hedged facts as claims                 confirming the claim          (kind claim)
  a different value for a detail, as a claim         confirming the claim          (kind claim)
  a new entry that may be a duplicate (+ suspected)  the merge                     (kind merge)
  an entry of a new type, as unclassified            the type                      (kind schema; repeats join it)
  —                                                  a fact of a new relation type (+ kind schema)
  —                                                  "never true" (retraction)
  —                                                  ending a fact the owner stated
A claim another message confirms settles its pending proposal (superseded)."""
from kb import config, timeutil, trace
from kb.ids import uuid7
from kb.schema.models import Proposal
from kb.services.context import ctx
from kb.store import nodes


def enabled() -> bool:
    return bool(config.get("auto_confirm", "enabled", default=True))


def _owner_stated(c, link_id: str, hints: list) -> bool:
    from kb.extract.apply import _find_link_owner
    owner = _find_link_owner(c.kp, link_id, hints)
    if owner is None:
        return False
    l = next(x for x in owner.links if x.id == link_id)
    return any(pv.recorded_by in ("user", "correction") for pv in l.provenance)


def split(user_id: str, p: Proposal) -> tuple[Proposal, list[dict]]:
    """(the part stored now, specs of the held items — completed after storing, when entity ids are known)."""
    c = ctx(user_id)
    main = p.model_copy(deep=True)
    held: list[dict] = []
    hints = []
    for pe in p.entities:
        if pe.resolution.decision == "match" and pe.resolution.matched_id:
            try:
                hints.append(nodes.load_node(c.kp, pe.resolution.matched_id))
            except nodes.NodeNotFound:
                pass
    keep_inv = []
    for inv in main.invalidations:
        if inv.action == "retract":
            held.append({"kind": "retraction", "invalidation": inv})
        elif _owner_stated(c, inv.link_id, hints):
            held.append({"kind": "overrides_owner", "invalidation": inv})
        else:
            keep_inv.append(inv)
    main.invalidations = keep_inv
    keep_links = []
    for pl in main.links:
        if pl.hold:
            held.append({"kind": pl.hold, "link": pl})
        else:
            keep_links.append(pl)
    main.links = keep_links
    for pe in main.entities:
        if pe.resolution.suspected_same_as:
            held.append({"kind": "merge", "ref": pe.ref, "candidates": list(pe.resolution.suspected_same_as),
                         "reason": pe.resolution.verdict_reason})
        if pe.type == "unclassified" and pe.attributes.get("suggested_type"):
            held.append({"kind": "new_entity_type", "type": pe.attributes["suggested_type"]})
    for ev in main.proposed_events:                      # an event of a new kind: kept as other, the kind waits
        if ev.suggested_kind:
            held.append({"kind": "new_event_kind", "name": ev.suggested_kind})
    return main, held


def _schema_proposal(c, open_: list[Proposal], change: dict, source_ids: list[str], made: list[Proposal]) -> Proposal:
    """One open schema proposal per suggested name: repeats add their sources to it."""
    key = next(iter(change))
    same = (lambda d: d == change[key]) if key == "add_link_endpoint" else \
        (lambda d: (d or {}).get("name") == change[key]["name"])
    for q in [*made, *open_]:
        if q.kind == "schema" and q.status == "open" and key in (q.schema_change or {}) and same(q.schema_change[key]):
            q.source_ids = sorted({*q.source_ids, *source_ids})
            if q not in made:
                made.append(q)
            return q
    q = Proposal(id=uuid7(), kind="schema", origin="message", source_ids=list(source_ids), schema_change=change,
                 flags=[{"add_entity_type": "new_entity_type", "add_event_kind": "new_event_kind",
                         "add_link_endpoint": "widen_relation"}.get(key, "new_link_type")],
                 created_at=timeutil.now_utc())
    made.append(q)
    return q


def held_proposals(user_id: str, p: Proposal, held: list[dict], outcome: dict) -> list[Proposal]:
    """Turn the held specs into proposals, now that the stored entities have ids (outcome['ref_ids'])."""
    from kb.services.review import _open_proposals
    c = ctx(user_id)
    ids = outcome.get("ref_ids", {})
    now = timeutil.now_utc()
    open_ = [q for q in _open_proposals(c) if q.kind == "schema"]
    made: list[Proposal] = []
    base = dict(origin=p.origin, source_ids=p.source_ids, parent_id=p.id, created_at=now,
                prompt_version=p.prompt_version, model=p.model, executor=p.executor)
    for h in held:
        k = h["kind"]
        if k in ("retraction", "overrides_owner"):
            made.append(Proposal(id=uuid7(), kind="extraction", invalidations=[h["invalidation"]],
                                 flags=["retraction" if k == "retraction" else "overrides_owner_fact"], **base))
        elif k == "merge":
            new_id = ids.get(h["ref"])
            for cand in h["candidates"]:
                if new_id:
                    made.append(Proposal(id=uuid7(), kind="merge", target={"keep_id": cand, "drop_id": new_id,
                                                                            "reason": h.get("reason")},
                                         flags=["merge_candidate"], **base))
        elif k == "new_event_kind":
            _schema_proposal(c, open_, {"add_event_kind": {"name": h["name"], "description": ""}}, p.source_ids, made)
        elif k == "new_entity_type":
            _schema_proposal(c, open_, {"add_entity_type": {"name": h["type"], "attributes": {}}}, p.source_ids, made)
        elif k == "unclassified_endpoint":
            pl = h["link"]
            ends = {pe.ref: pe.attributes.get("suggested_type") for pe in p.entities if pe.type == "unclassified"}
            st = ends.get(pl.from_ref) or ends.get(pl.to_ref)
            sp = _schema_proposal(c, open_, {"add_entity_type": {"name": st, "attributes": {}}}, p.source_ids, made)
            link = pl.model_copy(update={"from_ref": ids.get(pl.from_ref, pl.from_ref),
                                         "to_ref": ids.get(pl.to_ref, pl.to_ref), "hold": None})
            made.append(Proposal(id=uuid7(), kind="extraction", links=[link], target={"after_schema": sp.id},
                                 flags=["waits_for_new_type"], **base))
        elif k == "endpoint_not_allowed":               # a widening of the relation is suggested (D-034 item 4)
            from kb.services.review import endpoint_gap
            pl = h["link"]
            a, b = ids.get(pl.from_ref, pl.from_ref), ids.get(pl.to_ref, pl.to_ref)
            gap = endpoint_gap(c, pl.type, a, b)
            if gap is None:
                continue
            sp = _schema_proposal(c, open_, {"add_link_endpoint": gap}, p.source_ids, made)
            link = pl.model_copy(update={"from_ref": a, "to_ref": b, "hold": None})
            made.append(Proposal(id=uuid7(), kind="extraction", links=[link], target={"after_schema": sp.id},
                                 flags=["waits_for_widening"], **base))
        elif k == "new_link_type":
            pl = h["link"]
            a, b = ids.get(pl.from_ref, pl.from_ref), ids.get(pl.to_ref, pl.to_ref)
            types = []
            for x in (a, b):
                try:
                    types.append(nodes.load_node(c.kp, x).type)
                except nodes.NodeNotFound:
                    types.append("unclassified")
            sp = _schema_proposal(c, open_, {"add_link_type": {"name": pl.type, "from": [types[0]], "to": [types[1]],
                                                               "attributes": {}}}, p.source_ids, made)
            link = pl.model_copy(update={"from_ref": a, "to_ref": b, "hold": None})
            made.append(Proposal(id=uuid7(), kind="extraction", links=[link], target={"after_schema": sp.id},
                                 flags=[f"new_link_type:{pl.type}"], **base))
    for lid in outcome.get("claim_link_ids", []):
        made.append(Proposal(id=uuid7(), kind="claim", target={"link_id": lid, "node_id": _from_of(c, lid, ids)},
                             flags=["claim"], **base))
    for ac in outcome.get("attribute_claims", []):
        made.append(Proposal(id=uuid7(), kind="claim", target={k: v for k, v in ac.items() if k != "new"},
                             flags=["claim", "detail" if ac.get("new") else "attribute_change"], **base))
    return made


def _from_of(c, link_id: str, ids: dict) -> str | None:
    for eid in ids.values():
        try:
            if any(l.id == link_id and l.from_id == eid for l in nodes.load_node(c.kp, eid).links):
                return eid
        except nodes.NodeNotFound:
            continue
    return None


def settled_claims(user_id: str, confirmed: list[dict]) -> list[Proposal]:
    """Open claim proposals that another message has now confirmed."""
    if not confirmed:
        return []
    from kb.services.review import _open_proposals
    c = ctx(user_id)
    keys = {(x.get("link_id"), x.get("node_id"), x.get("attribute"), str(x.get("value"))) for x in confirmed}
    out = []
    for q in _open_proposals(c):
        t = q.target or {}
        if q.kind == "claim" and q.status == "open":
            k_link = (t.get("link_id"), None, None, "None")
            match = any(t.get("link_id") and t.get("link_id") == x[0] for x in keys) or \
                (t.get("node_id"), t.get("attribute"), str(t.get("value"))) in {(x[1], x[2], x[3]) for x in keys}
            if match:
                out.append(q.model_copy(update={"status": "superseded", "decided_at": timeutil.now_utc(),
                                                "decided_by": "auto",
                                                "outcome": {"confirmed_by_another_message": True}}))
    return out


def store(user_id: str, p: Proposal) -> dict:
    """Store the ordinary part now and queue each risky item for the owner. Returns a summary."""
    from kb.services.review import confirm, save_proposals
    with trace.step("pipeline", "review by exception: store ordinary items, hold risky ones", proposal_id=p.id) as st:
        main, held = split(user_id, p)
        try:                                # one commit: the proposal is written as applied (Phase 13 finding)
            out = confirm(user_id, main.id, by="auto", final_status="auto_applied", proposal=main)
        except Exception:
            save_proposals(user_id, [main])   # kept open, so the sweep finds it and stores it again
            raise
        outcome = out.model_dump()
        waiting = held_proposals(user_id, main, held, outcome)
        settled = settled_claims(user_id, outcome.get("confirmed_claims", []))
        if waiting or settled:
            save_proposals(user_id, [*waiting, *settled])
        summary = {"proposal_id": main.id, "stored_facts": len(out.created_link_ids),
                   "claims": len(outcome.get("claim_link_ids", [])) + len(outcome.get("attribute_claims", [])),
                   "confirmed_claims": len(outcome.get("confirmed_claims", [])),
                   "waiting": [{"id": q.id, "kind": q.kind, "flags": q.flags} for q in waiting]}
        st["output"] = summary
        st["summary"] = (f"{summary['stored_facts']} facts stored, {summary['claims']} claim(s), "
                         f"{len(waiting)} item(s) waiting for the owner")
        return summary
