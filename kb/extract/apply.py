"""apply_proposal (plan 2.6): turn a confirmed proposal into a knowledge CommitSet and, for its sources, a
ContentCommitSet (D-025). Phase 4 extends this with summaries, passages and review-by-exception splitting."""
import copy
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil
from kb.ids import uuid7
from kb.schema import registry
from kb.schema.models import AttributeClaim, Entity, Event, IdentityLink, Link, Proposal, Provenance, Series, Status
from kb.services.errors import KbError
from kb.store import links as links_mod
from kb.store import nodes
from kb.store.commit import CommitSet
from kb.store.layout import KnowledgePaths


class EntityEdit(BaseModel):
    name: str | None = None
    type: str | None = None
    attributes: dict[str, Any] | None = None


class LinkEdit(BaseModel):
    attributes: dict[str, Any] | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    drop: bool = False


class InvalidationEdit(BaseModel):
    drop: bool = False


class ProposalEdits(BaseModel):
    """Changes the owner makes when confirming (plan 2.5 `confirm`). Keys: entity ref; link / invalidation index."""
    entities: dict[str, EntityEdit] = Field(default_factory=dict)
    links: dict[int, LinkEdit] = Field(default_factory=dict)
    invalidations: dict[int, InvalidationEdit] = Field(default_factory=dict)


@dataclass
class Applied:
    cs: CommitSet
    source_ids: list[str]
    created_entity_ids: list[str] = field(default_factory=list)
    created_link_ids: list[str] = field(default_factory=list)
    closed_link_ids: list[str] = field(default_factory=list)
    retracted_link_ids: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    ref_ids: dict[str, str] = field(default_factory=dict)              # proposal ref → entity id
    added_attributes: dict[str, list[str]] = field(default_factory=dict)  # entity id → attribute keys it added
    attribute_claims: list[dict] = field(default_factory=list)         # {node_id, attribute, value} stored as claims
    claim_link_ids: list[str] = field(default_factory=list)            # facts stored as unconfirmed claims
    confirmed_claims: list[dict] = field(default_factory=list)         # claims another message confirmed
    reinforced_link_ids: list[str] = field(default_factory=list)       # known facts this message stated again
    redated: list[dict] = field(default_factory=list)                  # {link_id, old: [from, to], new: [from, to]}
    created_events: list[dict] = field(default_factory=list)           # events written (for undo)
    created_series: list[dict] = field(default_factory=list)           # schedules added (for undo)
    ended_series: list[dict] = field(default_factory=list)             # schedules ended: previous version
    events_updated: list[dict] = field(default_factory=list)           # plans settled: their previous version
    replaced_attributes: list[dict] = field(default_factory=list)      # the owner's own corrections {node_id, attribute,
                                                                       # old, new}
    alias_collisions: list[dict] = field(default_factory=list)         # names not added: another entry's (D-036 1)


def _name_taken(kp: KnowledgePaths, split, name: str, self_id: str | None) -> list[tuple[str, str]]:
    """(id, type) of other entries whose name — or the last part of a dotted name — is this text (D-036 item 1)."""
    from kb.store import names
    return [(h.id, h.type) for h in names.lookup(kp, name, split=split) if h.via in ("name", "segment") and h.id != self_id]


def _check_aliases(kp, split, e: Entity, wanted: list[str], idents: list, decided: dict, out: "Applied",
                   now) -> list[str]:
    """The alternative names that can be added; one already another entry's name is not added. For an entry of the
    same type the pair becomes a possible duplicate (suspected), unless the owner already decided it."""
    keep = []
    for a in wanted:
        taken = _name_taken(kp, split, a, e.id)
        if not taken:
            keep.append(a)
            continue
        for other, t in taken:
            pair = frozenset((e.id, other))
            ask = t == e.type and pair not in decided
            if ask:
                decided[pair] = "suspected"
                idents.append(IdentityLink(id=uuid7(), a_id=e.id, b_id=other, relation="same_as", confidence=0.5,
                                           status="suspected", reason=f"also called {a!r}, the other entry's name"[:300],
                                           created_at=now))
            out.alias_collisions.append({"node_id": e.id, "alias": a, "other_id": other, "ask": ask})
    return keep


def _decided_pairs(kp: KnowledgePaths) -> dict:
    """Pairs with a not-same decision or a possible-duplicate link already."""
    from kb.store import files
    d = kp.record_dir("identity_links")
    out = {}
    for f in (d.glob("*.json") if d.exists() else []):
        il = files.read_json(f, IdentityLink)
        if il.relation == "not_same_as" or il.status in ("suspected", "confirmed"):
            out[frozenset((il.a_id, il.b_id))] = il.relation if il.status != "suspected" else "suspected"
    return out


def apply_edits(p: Proposal, edits: ProposalEdits | None) -> Proposal:
    if not edits:
        return p
    p = p.model_copy(deep=True)
    refs = {e.ref for e in p.entities}
    for ref, ed in edits.entities.items():
        if ref not in refs:
            raise KbError("validation", f"edits: no entity with ref {ref!r}")
        e = next(x for x in p.entities if x.ref == ref)
        if ed.name is not None:
            e.name = ed.name
        if ed.type is not None:
            e.type = ed.type
        if ed.attributes is not None:
            e.attributes = {**e.attributes, **ed.attributes}
    for i, ed in edits.links.items():
        if not 0 <= i < len(p.links):
            raise KbError("validation", f"edits: no link at index {i}")
        l = p.links[i]
        for k in ("valid_from", "valid_to"):
            if getattr(ed, k) is not None:
                setattr(l, k, getattr(ed, k))
        if ed.attributes is not None:
            l.attributes = {**l.attributes, **ed.attributes}
    for i in edits.invalidations:
        if not 0 <= i < len(p.invalidations):
            raise KbError("validation", f"edits: no invalidation at index {i}")
    p.links = [l for i, l in enumerate(p.links) if not edits.links.get(i, LinkEdit()).drop]
    p.invalidations = [x for i, x in enumerate(p.invalidations) if not edits.invalidations.get(i, InvalidationEdit()).drop]
    return p


def apply_proposal(user_id: str, kp: KnowledgePaths, p: Proposal, schema: registry.MergedSchema,
                   by: str = "user") -> Applied:
    from kb import trace
    with trace.step("pipeline", f"apply {p.kind} proposal", proposal_id=p.id) as st:
        a = _apply_proposal(user_id, kp, p, schema, by)
        st["output"] = {"created_entities": a.created_entity_ids, "created_links": a.created_link_ids,
                        "closed_links": a.closed_link_ids, "retracted_links": a.retracted_link_ids, "flags": a.flags}
        st["summary"] = (f"+{len(a.created_entity_ids)} entities, +{len(a.created_link_ids)} facts, "
                         f"{len(a.closed_link_ids)} ended, {len(a.retracted_link_ids)} retracted")
        return a


def _apply_proposal(user_id: str, kp: KnowledgePaths, p: Proposal, schema: registry.MergedSchema,
                    by: str = "user") -> Applied:
    now = timeutil.now_utc()
    source = p.source_ids[0] if p.source_ids else uuid7()
    recorded_by = {"extraction": "extract", "correction": "correction", "import": "import"}.get(p.kind, "user")
    prov = lambda evidence=None, conf=1.0: Provenance(
        source_id=source, evidence=(evidence or None) and evidence[:300], prompt_version=p.prompt_version, model=p.model,
        executor=p.executor, recorded_at=now, recorded_by=recorded_by, confidence=conf)

    # 1. map refs
    refmap: dict[str, Entity] = {}
    upserts: dict[str, Entity] = {}
    idents: list[IdentityLink] = []
    conflicts = False
    out = Applied(cs=CommitSet(user_id=user_id, reason=p.id, by=by), source_ids=list(p.source_ids))
    from kb import contexts
    from kb.services.context import ctx
    c = ctx(user_id)
    split = c.split
    decided = _decided_pairs(kp)
    cx = contexts.load(kp)
    here = contexts.message_wall(c.cp, cx, p.source_ids)             # D-044/D-056: new entries join this wall
    for pe in p.entities:
        d = pe.resolution.decision
        if d == "merge_candidate":
            raise KbError("conflict", f"entity {pe.name!r} ({pe.ref}) may be a duplicate",
                          "resolve it with correct (same / not_same) first, or edit the proposal")
        if d == "new":
            t = registry.normalize_type(pe.type, schema)
            if t not in schema.entity_types:
                raise KbError("validation", f"entity {pe.name!r}: unknown type {pe.type!r}",
                              "approve the type with schema_propose first, or edit the type")
            sure = {k: v for k, v in pe.attributes.items() if k not in pe.claim_attributes}
            e = Entity(id=uuid7(), type=t, name=pe.name, aliases=[], attributes=sure,
                       context=contexts.stored(cx, pe.context or here),
                       schema_version=schema.schema_version, created_at=now, updated_at=now, provenance=[prov()])
            e.aliases = _check_aliases(kp, split, e, [a for a in dict.fromkeys(pe.aliases) if a != pe.name], idents,
                                       decided, out, now)
            out.created_entity_ids.append(e.id)
            for k in pe.claim_attributes:                           # details without a quote: claims
                if k in pe.attributes:
                    e.claims = {**(e.claims or {}), k: [AttributeClaim(value=pe.attributes[k], source_id=source,
                                                                       recorded_at=now, proposal_id=p.id)]}
                    out.attribute_claims.append({"node_id": e.id, "attribute": k, "value": pe.attributes[k],
                                                 "new": True})
            r = pe.resolution                                       # Phase 4.5: what the duplicate check said
            for other in r.suspected_same_as:
                if decided.get(frozenset((e.id, other))) == "suspected":
                    continue                                        # already asked for: its name was given as an alias
                idents.append(IdentityLink(id=uuid7(), a_id=e.id, b_id=other, relation="same_as",
                                           confidence=r.verdict_confidence or 0.5, status="suspected",
                                           reason=(r.verdict_reason or "possible duplicate")[:300], created_at=now))
            for other in r.not_same_as:
                idents.append(IdentityLink(id=uuid7(), a_id=e.id, b_id=other, relation="not_same_as",
                                           confidence=r.verdict_confidence or 0.5, status="confirmed",
                                           reason=("duplicate check: " + (r.verdict_reason or "different"))[:300],
                                           created_at=now))
        else:
            if not pe.resolution.matched_id:
                raise KbError("validation", f"entity {pe.ref}: decision 'match' needs matched_id")
            try:
                e = nodes.load_node(kp, pe.resolution.matched_id)
            except nodes.NodeNotFound:
                raise KbError("not_found", f"matched entity {pe.resolution.matched_id} no longer exists") from None
            e = e.model_copy(update={"attributes": dict(e.attributes),       # just read: only what is changed in
                                     "free_attributes": copy.deepcopy(e.free_attributes)})   # place below is copied
            changed = False
            if pe.name.casefold().startswith(e.name.casefold() + " ") and len(e.name.split()) == 1:
                e.aliases = [*e.aliases, e.name]                        # "Lena" → "Lena Park": the full name wins
                e.name = pe.name
                changed = True
            known = {e.name.casefold(), *(a.casefold() for a in e.aliases)}
            new_aliases = _check_aliases(kp, split, e, [a for a in dict.fromkeys([pe.name, *pe.aliases])
                                                        if a.casefold() not in known], idents, decided, out, now)
            if new_aliases:                                             # a new way of naming a known entity
                e.aliases = [*e.aliases, *new_aliases]
                changed = True
            for k, v in pe.attributes.items():
                if k == "suggested_type":
                    continue
                current = e.attributes.get(k, e.free_attributes.get(k))
                if current is None and k in pe.claim_attributes:        # no quote: a claim, not the value
                    if not any(cl.value == v for cl in (e.claims or {}).get(k, [])):
                        e.claims = {**(e.claims or {}), k: [*(e.claims or {}).get(k, []), AttributeClaim(
                            value=v, source_id=source, recorded_at=now, proposal_id=p.id)]}
                        out.attribute_claims.append({"node_id": e.id, "attribute": k, "value": v, "new": True})
                        changed = True
                    continue
                if current is None and any(cl.value == v for cl in (e.claims or {}).get(k, [])):
                    _replace_attribute(e, k, v, now, p.id)              # a quoted detail confirms its claim
                    out.confirmed_claims.append({"node_id": e.id, "attribute": k, "value": v})
                    out.added_attributes.setdefault(e.id, []).append(k)
                    changed = True
                elif current is None:
                    e.attributes[k] = v
                    out.added_attributes.setdefault(e.id, []).append(k)
                    changed = True
                elif current == v:
                    continue
                elif p.kind == "correction" or ("owner_note" in p.flags and k not in pe.claim_attributes):
                    _replace_attribute(e, k, v, now, p.id)              # the owner's own correction: applied (D-030 9)
                    out.replaced_attributes.append({"node_id": e.id, "attribute": k, "old": current, "new": v})
                    changed = True
                elif any(cl.value == v for cl in (e.claims or {}).get(k, [])):
                    _replace_attribute(e, k, v, now, p.id)              # a second message confirms the claim
                    out.confirmed_claims.append({"node_id": e.id, "attribute": k, "value": v})
                    changed = True
                else:                                                   # D-030 item 5: a claim beside the value
                    e.claims = {**(e.claims or {}), k: [*(e.claims or {}).get(k, []), AttributeClaim(
                        value=v, source_id=source, recorded_at=now, proposal_id=p.id)]}
                    out.attribute_claims.append({"node_id": e.id, "attribute": k, "value": v})
                    conflicts = changed = True
            if changed:
                e.updated_at = now
                e.provenance = [*e.provenance, prov()]
        refmap[pe.ref] = e
        out.ref_ids[pe.ref] = e.id
        if d == "new" or e.updated_at == now:
            upserts[e.id] = e

    for pe in p.entities:                             # the same person in another context: linked, not merged
        if pe.same_as_ref and pe.same_as_ref in refmap and refmap[pe.same_as_ref].id != refmap[pe.ref].id:
            pair = (refmap[pe.same_as_ref].id, refmap[pe.ref].id)
            if decided.get(frozenset(pair)) != "not_same_as":
                idents.append(IdentityLink(id=uuid7(), a_id=pair[0], b_id=pair[1], relation="same_as", confidence=1.0,
                                           status="confirmed", reason="one contact, emails in two contexts",
                                           created_at=now, decided_at=now))

    def resolve(ref: str) -> Entity:
        if ref in refmap:
            return refmap[ref]
        try:
            return nodes.load_node(kp, ref)
        except nodes.NodeNotFound:
            raise KbError("validation", f"link endpoint {ref!r} is neither a proposal ref nor an existing id") from None

    # 2. links
    new_links: list[Link] = []
    changed_links: list[Link] = []
    for pl in p.links:
        if pl.hold:                                   # waits on its own (Phase 4.6), e.g. a new relation type
            continue
        a, b = resolve(pl.from_ref), resolve(pl.to_ref)
        t = registry.normalize_type(pl.type, schema, "link_types")
        same = _same_fact(a, b, t, pl, changed_links)
        if same is not None:                          # stated again: one more source, not a second copy
            if any(v.source_id == source for v in same.provenance) and not (same.status == Status.proposed
                                                                           and not pl.claim):
                continue                              # the same message again (reextract): nothing new
            upd = {"provenance": [*same.provenance, prov(pl.evidence, pl.confidence)]}
            if same.status == Status.proposed and not pl.claim:
                upd["status"] = Status.confirmed      # a claim confirmed by another message (D-030 item 4)
                out.confirmed_claims.append({"node_id": a.id, "link_id": same.id})
            else:
                out.reinforced_link_ids.append(same.id)
            changed_links[:] = [x for x in changed_links if x.id != same.id]
            changed_links.append(same.model_copy(update=upd))
            continue
        l = Link(id=uuid7(), from_id=a.id, from_type=a.type, type=t, to_id=b.id, to_type=b.type,
                 attributes=dict(pl.attributes), valid_from=pl.valid_from, valid_to=pl.valid_to,
                 ended_by=pl.ended_by, recorded_at=now,
                 status=Status.proposed if pl.claim else Status.confirmed,       # D-030: a claim until confirmed
                 provenance=[prov(pl.evidence, pl.confidence)])
        new_links.append(l)
        out.created_link_ids.append(l.id)
        if pl.claim:
            out.claim_link_ids.append(l.id)

    # 3. invalidations
    for inv in p.invalidations:
        owner = _find_link_owner(kp, inv.link_id, [*refmap.values()])
        if owner is None:
            raise KbError("not_found", f"invalidation: link {inv.link_id} not found")
        old = next(l for l in owner.links if l.id == inv.link_id)
        if inv.action == "close":
            at = inv.at if isinstance(inv.at, str) else timeutil.to_utc(inv.at).date().isoformat()
            changed_links.append(links_mod.close(old, at, prov(inv.reason)))
            out.closed_link_ids.append(old.id)
        else:
            at = inv.at if not isinstance(inv.at, str) else now
            changed_links.append(links_mod.retract(old, at, prov(inv.reason)))
            out.retracted_link_ids.append(old.id)

    # 3b. the owner's own operations (corrections, Phase 6 / 7): details, claims, dates, events, schedules
    extra_events: list[Event] = []
    extra_series: list[Series] = []
    for op in p.extra_ops:
        if op["op"] in ("event_status", "event_date"):
            from kb.timeline.find import event_by_id
            old = event_by_id(kp, op["event_id"])
            if old is None:
                continue
            out.events_updated.append(old.model_dump(mode="json"))
            changed_by = {**old.attributes, "changed_by": [*old.attributes.get("changed_by", []),
                                                          {"source_id": source, "what": op["op"]}]}
            if op["op"] == "event_status":                # the original message stays the source
                extra_events.append(old.model_copy(update={"status": op["status"], "attributes": changed_by}))
            else:                                    # a new date may change the month: a new record replaces it
                extra_events.append(old.model_copy(update={"status": "withdrawn"}))
                moved = old.model_copy(update={"id": uuid7(), "occurred_on": op["occurred_on"],
                                               "attributes": changed_by})
                extra_events.append(moved)
                out.created_events.append(moved.model_dump(mode="json"))
            continue
        if op["op"] == "add_event":
            ev = Event(id=uuid7(), kind=op["kind"], title=op.get("title"), occurred_on=op["occurred_on"],
                       status=op.get("status", "happened"), participants=list(op.get("participants", [])),
                       place_id=op.get("place_id"), context_id=op.get("context_id"), provenance=prov("the owner"))
            extra_events.append(ev)
            out.created_events.append(ev.model_dump(mode="json"))
            continue
        if op["op"] in ("add_series", "end_series"):
            from kb.timeline import series as series_mod
            existing = {s.id: s for s in series_mod.all_series(kp)}
            today = timeutil.local_date(now).isoformat()
            if op["op"] == "end_series":
                old = existing.get(op["series_id"])
                if old is not None:
                    out.ended_series.append(old.model_dump(mode="json"))
                    extra_series.append(old.model_copy(update={"valid_to": op.get("ended") or today}))
                continue
            new = Series(id=uuid7(), title=op["title"], kind=op["kind"], rule=op["rule"],
                         participants=list(op.get("participants", [])), place_id=op.get("place_id"),
                         context_id=op.get("context_id"), valid_from=op.get("valid_from"),
                         provenance=[prov("the owner")], created_at=now)
            old = existing.get(op.get("replaces") or "")
            if old is not None and not old.valid_to:
                out.ended_series.append(old.model_dump(mode="json"))
                end = new.valid_from or today
                extra_series.append(old.model_copy(update={"valid_to": end, "replaced_by": new.id}))
                new = new.model_copy(update={"valid_from": end})
            extra_series.append(new)
            out.created_series.append(new.model_dump(mode="json"))
            continue
        if op["op"] == "remove_detail":
            e = refmap.get(op["node_id"])
            k = op["key"]
            old = e.attributes.get(k, e.free_attributes.get(k)) if e else None
            if e is None or old is None:
                continue
            e.free_attributes.setdefault("_history", {}).setdefault(k, []).append(
                {"value": old, "replaced_at": timeutil.iso(now), "by": p.id})
            e.attributes.pop(k, None) if k in e.attributes else e.free_attributes.pop(k, None)
            e.updated_at = now
            upserts[e.id] = e
            out.replaced_attributes.append({"node_id": e.id, "attribute": k, "old": old, "new": None})
        elif op["op"] == "fix_dates":
            owner = _find_link_owner(kp, op["link_id"], [*refmap.values()])
            old = next((l for l in owner.links if l.id == op["link_id"]), None) if owner else None
            if old is not None:
                changed_links[:] = [x for x in changed_links if x.id != old.id]
                changed_links.append(old.model_copy(update={"valid_from": op.get("valid_from"),
                                                            "valid_to": op.get("valid_to"),
                                                            "provenance": [*old.provenance, prov("dates corrected by the owner")]}))
                out.redated.append({"link_id": old.id, "old": [old.valid_from, old.valid_to],
                                    "new": [op.get("valid_from"), op.get("valid_to")]})
        elif op["op"] == "confirm_claim" and op.get("link_id"):
            owner = _find_link_owner(kp, op["link_id"], [*refmap.values()])
            old = next((l for l in owner.links if l.id == op["link_id"]), None) if owner else None
            if old is not None and old.status == Status.proposed:
                changed_links.append(old.model_copy(update={"status": Status.confirmed,
                                                            "provenance": [*old.provenance, prov("confirmed by the owner")]}))
                out.confirmed_claims.append({"node_id": owner.id, "link_id": old.id})
        elif op["op"] == "confirm_claim":
            e = refmap.get(op["node_id"])
            claims = (e.claims or {}).get(op["key"], []) if e else []
            if claims:
                v = claims[-1].value
                _replace_attribute(e, op["key"], v, now, p.id)
                e.updated_at = now
                upserts[e.id] = e
                out.confirmed_claims.append({"node_id": e.id, "attribute": op["key"], "value": v})

    # 4. events (participants may be proposal refs)
    events = [ev.model_copy(update={"participants": [refmap[x].id if x in refmap else x for x in ev.participants],
                                    "context_id": refmap[ev.context_id].id if ev.context_id in refmap else ev.context_id})
              for ev in p.events]
    for pe_ in p.proposed_events:
        new = Event(id=uuid7(), kind=pe_.kind, occurred_on=pe_.occurred_on,
                    participants=[resolve(x).id for x in pe_.participants],
                    context_id=resolve(pe_.context_ref).id if pe_.context_ref else None,
                    place_id=resolve(pe_.place_ref).id if pe_.place_ref else None, title=pe_.title,
                    status=pe_.status, ends_on=pe_.ends_on, at=pe_.at,
                    attributes={"suggested_kind": pe_.suggested_kind} if pe_.suggested_kind else {},
                    provenance=prov())
        plan = _matching_plan(kp, new) if new.status in ("happened", "cancelled") else None
        if plan is not None:                         # a plan settled by this message (D-033 item 1)
            same_month = plan.occurred_on[:7] == new.occurred_on[:7]
            settled = plan.model_copy(update={"status": new.status, "provenance": new.provenance,
                                              "title": plan.title or new.title,
                                              "occurred_on": new.occurred_on if same_month else plan.occurred_on,
                                              "participants": list(dict.fromkeys([*plan.participants,
                                                                                  *new.participants]))})
            events.append(settled)
            out.events_updated.append(plan.model_dump(mode="json"))
        else:
            events.append(new)
            out.created_events.append(new.model_dump(mode="json"))

    # 5. recurring schedules (Phase 7.3): a new one; a change ends the old one
    from kb.timeline import series as series_mod
    series_out: list[Series] = []
    for ps in p.proposed_series:
        ctx_id = resolve(ps.context_ref).id if ps.context_ref else None
        new = Series(id=uuid7(), title=ps.title, kind=ps.kind, rule=ps.rule,
                     participants=[resolve(x).id for x in ps.participants],
                     place_id=resolve(ps.place_ref).id if ps.place_ref else None, context_id=ctx_id,
                     valid_from=ps.valid_from, provenance=[prov(ps.evidence)], created_at=now)
        old = None
        if ps.replaces:
            old = next((s for s in series_mod.all_series(kp) if s.id == ps.replaces), None)
        elif ctx_id:                                   # the same group's schedule of the same kind: a change
            same = [s for s in series_mod.involving(kp, {ctx_id}) if s.context_id == ctx_id and s.kind == new.kind
                    and s.rule != new.rule]
            old = same[0] if len(same) == 1 else None
        if old is not None and not old.valid_to:
            end = new.valid_from or now.date().isoformat()
            series_out.append(old.model_copy(update={"valid_to": end, "replaced_by": new.id}))
            out.ended_series.append(old.model_dump(mode="json"))
            if not new.valid_from:
                new = new.model_copy(update={"valid_from": end})
        series_out.append(new)
        out.created_series.append(new.model_dump(mode="json"))

    events += extra_events
    series_out += extra_series
    out.flags = sorted(set(p.flags) | ({"attribute_conflict"} if conflicts else set()))
    out.cs = CommitSet(user_id=user_id, reason=p.id, by=by, entities_upsert=list(upserts.values()),
                       links_upsert=new_links + changed_links, events_append=events, identity_links_upsert=idents,
                       series_upsert=series_out,
                       reembed_entity_ids=sorted(upserts))
    return out


PLAN_WINDOW_DAYS = 3
SOCIAL = {"encounter", "meal", "visit", "celebration", "trip"}     # the same occasion may be told as any of these


def _matching_plan(kp: KnowledgePaths, ev: Event):
    """A planned event this one settles: compatible kind, a shared participant (besides nobody), within 3 days."""
    from datetime import timedelta
    from kb.extract.dates import date_start
    from kb.store import events as events_mod
    d = date_start(ev.occurred_on)
    if d is None or len(ev.occurred_on) < 10:
        return None
    months = {((d + timedelta(days=k)).year, (d + timedelta(days=k)).month) for k in (-PLAN_WINDOW_DAYS, 0,
                                                                                   PLAN_WINDOW_DAYS)}
    best = None
    for y, m in sorted(months):
        for p in events_mod.read_month(kp, y, m, ev.kind if ev.kind == "run" else "encounter"):
            if p.status != "planned":
                continue
            ok_kind = p.kind == ev.kind or "other" in (p.kind, ev.kind) or {p.kind, ev.kind} <= SOCIAL
            pd = date_start(p.occurred_on)
            near = pd is not None and abs((pd - d).days) <= PLAN_WINDOW_DAYS
            shared = set(p.participants) & set(ev.participants)
            if ok_kind and near and len(shared) >= min(2, len(p.participants)):     # e.g. me + Claire
                if best is None or abs((date_start(best.occurred_on) - d).days) > abs((pd - d).days):
                    best = p
    return best


def _replace_attribute(e: Entity, k: str, v, now, proposal_id: str) -> None:
    """v becomes the value; the old one goes to history; a claim for v is settled."""
    old = e.attributes.get(k, e.free_attributes.get(k))
    if old is not None:
        e.free_attributes.setdefault("_history", {}).setdefault(k, []).append(
            {"value": old, "replaced_at": timeutil.iso(now), "by": proposal_id})
    if k in e.free_attributes and k not in e.attributes:
        e.free_attributes[k] = v
    else:
        e.attributes[k] = v
    if e.claims and k in e.claims:
        rest = [c for c in e.claims[k] if c.value != v]
        e.claims = {**{x: y for x, y in e.claims.items() if x != k}, **({k: rest} if rest else {})} or None


def _compatible(a: str | None, b: str | None) -> bool:
    return a is None or b is None or a == b or a.startswith(b) or b.startswith(a)


def _same_fact(a: Entity, b: Entity, t: str, pl, pending: list[Link]) -> Link | None:
    """An existing (or already changed) fact a -t-> b with compatible dates and attributes."""
    current = {l.id: l for l in a.links}
    current.update({l.id: l for l in pending if l.from_id == a.id})
    for l in current.values():
        if l.type != t or l.from_id != a.id or l.to_id != b.id or l.status == Status.retracted or l.valid_to:
            continue
        if not _compatible(l.valid_from, pl.valid_from):
            continue
        if any(k in l.attributes and l.attributes[k] != v for k, v in pl.attributes.items()):
            continue
        return l
    return None


def _find_link_owner(kp: KnowledgePaths, link_id: str, hints: list[Entity]) -> Entity | None:
    for e in hints:
        if any(l.id == link_id for l in e.links):
            return e
    for path in nodes.iter_node_paths(kp):            # Phase 4: a link-id index replaces this scan
        e = nodes._read(path)
        if any(l.id == link_id for l in e.links):
            return e
    return None
