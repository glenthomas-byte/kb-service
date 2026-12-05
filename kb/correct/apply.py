"""Applying a correction (plan 6.3, D-032): the owner's word, applied at once.

  1 the owner's words are stored as a message (channel `correction`, archived, the owner's own note) — the source of
    every change
  2 one Proposal(kind=correction, origin=user) with the facts to add, the facts to end or withdraw, details to set,
    remove or confirm, and claims to confirm → stored in one knowledge commit (auto_applied, by the owner);
    summaries refresh in the same commit; undo_proposal reverses it
  3 messages of facts withdrawn as never true are marked disputed (D-032 item 2)
  4 merge / split / not_same run through their own functions (their own commits; not reversed by undo)"""
from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.content import disputed as disputed_mod
from kb.content import sources as src_mod
from kb.content.store import ContentCommitSet, commit_content
from kb.correct import changes as ch
from kb.ids import uuid7
from kb.schema.models import (Invalidation, Proposal, ProposedEntity, ProposedLink, Resolution, Source,
                              SourceMention)
from kb.services import review
from kb.services.context import ctx, embedder
from kb.services.errors import KbError
from kb.store import nodes


class CorrectOut(BaseModel):
    status: str                                    # applied | ask_owner | nothing_to_change
    proposal_id: str | None = None
    source_id: str | None = None                   # the owner's words, stored as a message
    question: str | None = None                    # ask_owner: put this to the owner, then correct again
    created_link_ids: list[str] = Field(default_factory=list)
    ended_link_ids: list[str] = Field(default_factory=list)
    withdrawn_link_ids: list[str] = Field(default_factory=list)
    changed_details: list[str] = Field(default_factory=list)
    confirmed_claims: int = 0
    disputed_source_ids: list[str] = Field(default_factory=list)
    merged: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    test_case_id: str | None = None
    answer_again: dict | None = None               # fresh material for the corrected question (step 3)


def _store_words(user_id: str, text: str, mentioned: list[str]) -> str:
    from kb.ingest import scrub
    text, removed = scrub.clean(text)                                         # D-058: secrets never stored
    c = ctx(user_id)
    now = timeutil.now_utc()
    s = Source(id=uuid7(), tier="archive", channel="correction", priority="high", received_at=now, ingested_at=now,
               text=text, hash=src_mod.source_hash(f"{text}|{now.isoformat()}"), secrets_removed=removed,
               mentions=[SourceMention(entity_id=i, how="extracted") for i in dict.fromkeys(mentioned)])
    commit_content(ContentCommitSet(user_id=user_id, reason="the owner's correction", by="user", sources_put=[s]),
                   embedder=embedder())
    return s.id


def _ref(o, side) -> str | None:
    v = getattr(o, side)
    return v if isinstance(v, str) else None


def apply(user_id: str, text: str, checked: ch.Checked, answer=None, node_id: str | None = None) -> CorrectOut:
    if checked.errors:
        raise KbError("validation", "correction refused: " + "; ".join(checked.errors[:10]),
                      "fix the operations (see the correct tool's description) and call correct again")
    if checked.ask_owner:
        return CorrectOut(status="ask_owner", question=checked.ask_owner, notes=checked.notes)
    c = ctx(user_id)
    ops = checked.operations
    if all(isinstance(o, ch.AnswerOnly) for o in ops):
        out = CorrectOut(status="nothing_to_change", notes=[*checked.notes, *(o.why for o in ops)])
        out.test_case_id = _test_case(user_id, text, ops, answer, None, [])
        out.answer_again = _answer_again(user_id, answer)
        return out
    out = CorrectOut(status="applied", notes=list(checked.notes))
    with trace.step("pipeline", "apply the owner's correction", operations=[o.op for o in ops]) as st:
        # entities involved (matched) and new ones
        ents: dict[str, ProposedEntity] = {}

        def known(i: str):
            if i not in ents:
                e = nodes.load_node(c.kp, i)
                ents[i] = ProposedEntity(ref=i, type=e.type, name=e.name,
                                         resolution=Resolution(decision="match", matched_id=e.id))
            return ents[i]

        links, invs, extra, n = [], [], [], 0
        mentioned = [node_id] if node_id else []
        for o in ops:
            if isinstance(o, ch.FixDates):
                hint = o.node_id or next((x for x in (answer.node_ids if answer else []) if _owns(c, x, o.link_id)),
                                         None)
                if hint:
                    known(hint)
                    mentioned.append(hint)
                extra.append(o.model_dump())
            elif isinstance(o, (ch.RetractFact, ch.EndFact)):
                hint = o.node_id or next((x for x in (answer.node_ids if answer else []) if _owns(c, x, o.link_id)),
                                         None)
                if hint:
                    known(hint)
                    mentioned.append(hint)
                if isinstance(o, ch.RetractFact):
                    invs.append(Invalidation(link_id=o.link_id, action="retract", at=timeutil.now_utc(),
                                             reason=f"the owner: {text[:250]}"))
                else:
                    invs.append(Invalidation(link_id=o.link_id, action="close",
                                             at=o.ended or timeutil.local_date(timeutil.now_utc()).isoformat(),
                                             reason=f"the owner: {text[:250]}"))
            elif isinstance(o, ch.AddFact):
                refs = []
                for side in ("from_", "to"):
                    v = getattr(o, side)
                    if isinstance(v, str):
                        known(v)
                        refs.append(v)
                        mentioned.append(v)
                    else:
                        n += 1
                        ref = f"n{n}"
                        ents[ref] = ProposedEntity(ref=ref, type=v.type, name=v.name,
                                                   resolution=Resolution(decision="new"))
                        refs.append(ref)
                links.append(ProposedLink(from_ref=refs[0], type=o.type, to_ref=refs[1], attributes=o.attributes,
                                          valid_from=o.valid_from, valid_to=o.valid_to,
                                          evidence=f"the owner: {text[:250]}", confidence=1.0))
            elif isinstance(o, ch.SetDetail):
                pe = known(o.node_id)
                pe.attributes = {**pe.attributes, o.key: o.value}
                mentioned.append(o.node_id)
            elif isinstance(o, (ch.EventStatus, ch.EventDate, ch.AddEvent, ch.AddSeries, ch.EndSeries)):
                extra.append(o.model_dump(mode="json"))
                mentioned += [x for x in (getattr(o, "participants", None) or [])]
            elif isinstance(o, (ch.RemoveDetail, ch.ConfirmClaim)):
                if o.node_id:
                    known(o.node_id)
                    mentioned.append(o.node_id)
                extra.append(o.model_dump(exclude_none=True))
        sid = _store_words(user_id, text, mentioned)
        out.source_id = sid
        if ents or links or invs or extra:
            p = Proposal(id=uuid7(), kind="correction", origin="user", source_ids=[sid], entities=list(ents.values()),
                         links=links, invalidations=invs, extra_ops=extra, created_at=timeutil.now_utc(),
                         flags=["owner_correction"], edits={"text": text, "answer_id": answer.id if answer else None,
                                                            "operations": [o.model_dump(mode="json", by_alias=True)
                                                                           for o in ops]})
            review.save_proposals(user_id, [p], by="user")
            r = review.confirm(user_id, p.id, by="user", final_status="auto_applied")
            out.proposal_id = p.id
            out.created_link_ids = r.created_link_ids
            out.ended_link_ids = r.closed_link_ids
            out.withdrawn_link_ids = r.retracted_link_ids
            out.changed_details = [f"{x['attribute']}: {x['old']!r} → {x['new']!r}" for x in r.replaced_attributes] + \
                [f"{k}: added" for i, ks in r.added_attributes.items() for k in ks]
            out.confirmed_claims = len(r.confirmed_claims)
            out.changed_details += [f"dates of {x['link_id']}: {x['old']} → {x['new']}" for x in r.redated]
            # the owner has decided: waiting items about the same facts are settled
            touched = {*r.retracted_link_ids, *r.closed_link_ids}
            settled = [q.model_copy(update={"status": "superseded", "decided_at": timeutil.now_utc(),
                                            "decided_by": "user", "outcome": {"settled_by_correction": p.id}})
                       for q in review._open_proposals(c) if q.id != p.id
                       and ({i.link_id for i in q.invalidations} & touched
                            or (q.kind == "claim" and (q.target or {}).get("link_id") in touched))]
            from kb.extract import review_split
            settled += [q for q in review_split.settled_claims(user_id, r.confirmed_claims)
                        if q.id not in {x.id for x in settled}]
            if settled:
                review.save_proposals(user_id, settled, by="user")
                out.notes.append(f"{len(settled)} waiting item(s) about the same facts settled")
            # 3. the messages of facts withdrawn as never true
            for lid in r.retracted_link_ids:
                srcs = _sources_of(c, lid, list(ents))
                srcs = [s for s in srcs if s != sid]
                if srcs:
                    disputed_mod.mark(c.cp, srcs, lid, p.id)
                    out.disputed_source_ids += srcs
        # 4. identity operations
        for o in ops:
            if isinstance(o, ch.NotSame):
                review.reject_merge(user_id, o.a, o.b, f"the owner: {text[:250]}")
                out.notes.append("recorded as different entries")
            elif isinstance(o, ch.Same):
                m = review.merge(user_id, o.keep, o.drop, f"the owner: {text[:250]}")
                out.merged.append(f"{m.dropped_id} → {m.kept_id}")
            elif isinstance(o, ch.Split):
                s = review.split(user_id, o.node_id, o.new_name, o.link_ids, o.aliases, f"the owner: {text[:250]}")
                out.notes.append(f"split: new entry {s.new_id}")
        if any(isinstance(o, (ch.Same, ch.Split, ch.NotSame)) for o in ops):
            out.notes.append("merges, splits and 'different' records are not reversed by undo_proposal")
        out.test_case_id = _test_case(user_id, text, ops, answer, out.proposal_id,
                                      [out.source_id] if out.source_id else [], out.created_link_ids)
        out.answer_again = _answer_again(user_id, answer)
        st["output"] = out.model_dump(exclude={"answer_again"})
        st["summary"] = (f"{len(out.created_link_ids)} added, {len(out.ended_link_ids)} ended, "
                         f"{len(out.withdrawn_link_ids)} withdrawn, {len(out.changed_details)} details, "
                         f"{out.confirmed_claims} confirmed, {len(out.disputed_source_ids)} message(s) disputed")
    return out


def _test_case(user_id: str, text: str, ops, answer, proposal_id: str | None, source_ids: list[str],
               created_link_ids: list[str] = ()) -> str:
    """Every correction is kept as a test case for the quality checks (Phase 9): what was asked and answered, what
    the owner said, and how memory was changed."""
    from kb.schema.models import TestCase
    from kb.store.commit import CommitSet, commit
    from kb.quality.owner import checks_for
    c = ctx(user_id)
    checks, domain = checks_for(user_id, ops, list(created_link_ids))
    if answer and (answer.decomposition.get("constraints") or {}).get("domain"):
        domain = answer.decomposition["constraints"]["domain"]
    tc = TestCase(id=uuid7(), kind="correction", domain=domain, checks=checks, source_ids=source_ids or (answer.source_ids if answer else []),
                  expected={"owner_said": text,
                            "operations": [o.model_dump(mode="json", by_alias=True) for o in ops],
                            **({"question": answer.question, "plan": answer.decomposition, "answer": answer.text,
                                "cited": answer.cited, "answer_id": answer.id} if answer else {})},
                  created_from=proposal_id or (answer.id if answer else uuid7()),
                  schema_version=c.schema.schema_version, prompt_version=answer.model or "client" if answer else "client",
                  created_at=timeutil.now_utc())
    commit(CommitSet(user_id=user_id, reason=f"test case {tc.id}", by="user", tests_upsert=[tc]), embedder=embedder())
    return tc.id


def _answer_again(user_id: str, answer) -> dict | None:
    """When an answer was corrected: fresh material for the same question, to answer again (and record_answer)."""
    if answer is None or not answer.decomposition:
        return None
    from kb.retrieve import retrieve as retrieve_mod
    m = retrieve_mod.retrieve(user_id, answer.decomposition, answer.search_messages)
    return m.model_dump(mode="json")


def _owns(c, entity_id: str, link_id: str) -> bool:
    try:
        return any(l.id == link_id for l in nodes.load_node(c.kp, entity_id).links)
    except nodes.NodeNotFound:
        return False


def _sources_of(c, link_id: str, hints: list[str]) -> list[str]:
    for i in hints:
        try:
            e = nodes.load_node(c.kp, i)
        except (nodes.NodeNotFound, ValueError):
            continue
        for l in e.links:
            if l.id == link_id:
                return list(dict.fromkeys(pv.source_id for pv in l.provenance
                                          if pv.recorded_by not in ("user", "correction")))
    return []
