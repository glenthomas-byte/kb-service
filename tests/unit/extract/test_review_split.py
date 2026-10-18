"""Phase 4 step 4: review by exception — ordinary items stored at once, each risky item waits on its own; claims;
undo (plan 4.6, D-015, D-030)."""
import pytest

from kb import config
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.schema.models import (Invalidation, Proposal, ProposedEntity, ProposedLink, Provenance, Resolution, Status)
from kb.services import context, review
from kb.services.ingest import ingest
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel"), "theo": ent("person", "Theo Brooks", attributes={"notes": "x"},
                                                        free_attributes={"city": "Austin"}),
         "rail": ent("organization", "Rail Company"), "league": ent("group", "Tuesday league"),
         "acme": ent("organization", "Acme")}
    owner_said = Provenance(source_id=uuid7(), recorded_at=NOW, recorded_by="user")
    extracted = lambda: [Provenance(source_id=uuid7(), recorded_at=NOW, recorded_by="extract")]
    ls = {"rail": link(e["dev"], "works_at", e["rail"], provenance=extracted()),
          "league": link(e["theo"], "member_of", e["league"], provenance=extracted()),
          "acme": link(e["dev"], "works_at", e["acme"], provenance=[owner_said])}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    return e, ls


def _src(user, text="a message"):
    return ingest(user, [RawItem(text=text)]).items[0].source_id


def m(eid, name, type_="person"):
    return ProposedEntity(ref=eid, type=type_, name=name, resolution=Resolution(decision="match", matched_id=eid))


def new(ref, name, type_="person", **res):
    return ProposedEntity(ref=ref, type=type_, name=name, resolution=Resolution(decision="new", **res))


def lk(f, type_, t, evidence="x", conf=0.95, **kw):
    return ProposedLink(from_ref=f, type=type_, to_ref=t, evidence=evidence, confidence=conf, **kw)


def run(user, **kw):
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[kw.pop("source", None) or _src(user, str(uuid7()))],
                 created_at=NOW, **kw)
    return review_split.store(user, p)


def kp(user):
    return KnowledgePaths.for_user(user)


def node(user, eid):
    return nodes.load_node(kp(user), eid)


def waiting(user):
    return {q.kind + ":" + ",".join(sorted(q.flags)): q for q in
            (review.load_proposal(context.ctx(user), x.id) for x in
             [*review.pending(user).proposals, *review.unconfirmed(user).proposals])}


def test_ordinary_facts_are_stored_and_the_message_archived(user, world):
    e, _ = world
    sid = _src(user, "Dev's son Arjun")
    out = run(user, source=sid, entities=[m(e["dev"].id, "Dev Patel"), new("n1", "Arjun")],
              links=[lk(e["dev"].id, "related_to", "n1", "his son Arjun", attributes={"relation": "son"})])
    assert out["stored_facts"] == 1 and out["waiting"] == [] and review.pending(user).proposals == []
    s = src_mod.load(ContentPaths.for_user(user), sid)
    assert s.tier == "archive" and s.extraction_ids == [out["proposal_id"]]


def test_claims_wait_and_are_confirmed_by_another_message(user, world):
    e, _ = world
    run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["league"].id, "Tuesday league", "group")],
        links=[lk(e["dev"].id, "member_of", e["league"].id, "I think Dev joined", 0.69, claim=True)])
    [claim] = waiting(user).values()
    assert claim.kind == "claim"
    l = next(x for x in node(user, e["dev"].id).links if x.to_id == e["league"].id)
    assert l.status == Status.proposed
    out = run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["league"].id, "Tuesday league", "group")],
              links=[lk(e["dev"].id, "member_of", e["league"].id, "Dev plays in the league", 0.95)])
    assert out["confirmed_claims"] == 1 and out["stored_facts"] == 0                # no second copy
    l = next(x for x in node(user, e["dev"].id).links if x.to_id == e["league"].id)
    assert l.status == Status.confirmed and len(l.provenance) == 2
    assert review.unconfirmed(user).proposals == []                                # the claim is settled
    u = review.undo_proposal(user, out["proposal_id"])                             # undo the confirming message
    l = next(x for x in node(user, e["dev"].id).links if x.to_id == e["league"].id)
    assert l.status == Status.proposed and len(l.provenance) == 1
    [back] = review.unconfirmed(user).proposals                                    # the claim waits again
    assert back.summary_line == "claim: Dev Patel member_of Tuesday league (unconfirmed)"


@pytest.mark.parametrize("accept", [True, False])
def test_owner_settles_a_claim(user, world, accept):
    e, _ = world
    run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["league"].id, "Tuesday league", "group")],
        links=[lk(e["dev"].id, "member_of", e["league"].id, "maybe Dev joined", 0.5, claim=True)])
    [claim] = waiting(user).values()
    (review.confirm if accept else review.reject)(user, claim.id)
    l = next(x for x in node(user, e["dev"].id).links if x.to_id == e["league"].id)
    assert l.status == (Status.confirmed if accept else Status.retracted)


def test_a_changed_detail_is_a_claim_beside_the_value(user, world):
    e, _ = world
    theo = ProposedEntity(ref=e["theo"].id, type="person", name="Theo Brooks", attributes={"city": "Dallas"},
                          resolution=Resolution(decision="match", matched_id=e["theo"].id))
    run(user, entities=[theo])
    t = node(user, e["theo"].id)
    assert t.free_attributes["city"] == "Austin" and t.claims["city"][0].value == "Dallas"
    [claim] = waiting(user).values()
    assert "attribute_change" in claim.flags and "city = 'Dallas'" in review.unconfirmed(user).proposals[0].summary_line
    review.confirm(user, claim.id)
    t = node(user, e["theo"].id)
    assert t.free_attributes["city"] == "Dallas" and t.claims is None
    assert t.free_attributes["_history"]["city"][0]["value"] == "Austin"
    assert any(l.id == world[1]["league"].id and l.status == Status.confirmed for l in t.links)   # untouched


def test_retractions_and_endings_of_owner_facts_wait(user, world):
    e, ls = world
    out = run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["theo"].id, "Theo Brooks")],
              invalidations=[Invalidation(link_id=ls["league"].id, action="retract", at=NOW, reason="never true"),
                             Invalidation(link_id=ls["rail"].id, action="close", at="2026-09", reason="left Rail"),
                             Invalidation(link_id=ls["acme"].id, action="close", at="2026-09", reason="left Acme")])
    dev = node(user, e["dev"].id)
    assert next(l for l in dev.links if l.id == ls["rail"].id).valid_to == "2026-09"      # extracted fact: ended
    assert next(l for l in dev.links if l.id == ls["acme"].id).valid_to is None          # owner's fact: waits
    w = waiting(user)
    assert set(w) == {"extraction:retraction", "extraction:overrides_owner_fact"}
    assert all(q.parent_id == out["proposal_id"] for q in w.values())
    lines = {x.summary_line for x in review.pending(user).proposals}             # the owner reads what is at stake
    assert lines == {"never true: Theo Brooks member_of Tuesday league — “never true”",
                     "ends your own fact (close): Dev Patel works_at Acme — “left Acme”"}
    review.confirm(user, w["extraction:retraction"].id)
    assert next(l for l in node(user, e["theo"].id).links if l.id == ls["league"].id).status == Status.retracted


@pytest.mark.parametrize("decide", ["confirm", "reject"])
def test_possible_duplicates_are_stored_new_and_the_merge_waits(user, world, decide):
    e, _ = world
    out = run(user, entities=[new("n1", "Devin", suspected_same_as=[e["dev"].id], verdict_confidence=0.8,
                                  verdict_reason="same league"), m(e["league"].id, "Tuesday league", "group")],
              links=[lk("n1", "member_of", e["league"].id)])
    [q] = waiting(user).values()
    assert q.kind == "merge" and q.target["keep_id"] == e["dev"].id
    devin = q.target["drop_id"]
    assert node(user, devin).name == "Devin"
    getattr(review, decide)(user, q.id)
    if decide == "confirm":
        assert node(user, devin).id == e["dev"].id and "Devin" in node(user, e["dev"].id).aliases   # redirected
    else:
        assert node(user, devin).name == "Devin" and review.pending(user).proposals == []


def test_new_entity_type_waits_and_retypes_on_approval(user, world):
    e, _ = world
    rex = new("n1", "Rex", "unclassified")
    rex.attributes = {"suggested_type": "pet"}
    out = run(user, entities=[m(e["dev"].id, "Dev Patel"), rex],
              links=[lk(e["dev"].id, "owns", "n1")])                   # a general relation: stored now
    [rex_id] = review.load_proposal(context.ctx(user), out["proposal_id"]).outcome["created_entity_ids"]
    assert node(user, rex_id).type == "unclassified"
    fido = new("n1", "Fido", "unclassified")
    fido.attributes = {"suggested_type": "pet"}
    run(user, entities=[m(e["dev"].id, "Dev Patel"), fido],          # a specific relation: waits for the type
        links=[lk(e["dev"].id, "related_to", "n1", hold="unclassified_endpoint", attributes={"relation": "dog"})])
    w = waiting(user)
    sp = next(q for q in w.values() if q.kind == "schema")
    assert len(sp.source_ids) == 2 and "extraction:waits_for_new_type" in w   # the second suggestion joined
    r = review.confirm(user, sp.id)
    assert sum("unclassified → pet" in x for x in r.warnings) == 2
    assert any("still waits: related_to must allow pet" in x for x in r.warnings)   # a widening is suggested
    assert node(user, rex_id).type == "pet" and node(user, rex_id).id == rex_id       # re-typed in place
    assert {l.to_type for l in node(user, e["dev"].id).links if l.type == "owns"} == {"pet"}
    w = waiting(user)
    widen = next(q for q in w.values() if q.kind == "schema")
    assert widen.schema_change == {"add_link_endpoint": {"link_type": "related_to", "side": "to", "entity_type": "pet"}}
    assert "extraction:waits_for_new_type,waits_for_widening" in w
    r = review.confirm(user, widen.id)                                 # the owner widens it: the fact is stored
    assert any("held fact released" in x for x in r.warnings)
    assert any(l.type == "related_to" and l.to_type == "pet" for l in node(user, e["dev"].id).links)


def test_new_relation_type_waits_for_the_schema(user, world):
    e, _ = world
    run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["rail"].id, "Rail Company", "organization")],
        links=[lk(e["dev"].id, "founded", e["rail"].id, hold="new_link_type")])
    w = waiting(user)
    held = next(q for q in w.values() if q.kind == "extraction")
    schema = next(q for q in w.values() if q.kind == "schema")
    with pytest.raises(Exception, match="not approved yet"):
        review.confirm(user, held.id)
    review.confirm(user, schema.id)
    assert any(l.type == "founded" for l in node(user, e["dev"].id).links)
    assert review.load_proposal(context.ctx(user), held.id).status == "confirmed"


def test_undo_reverses_one_extraction(user, world):
    e, ls = world
    theo = ProposedEntity(ref=e["theo"].id, type="person", name="Theo Brooks", attributes={"job": "nurse"},
                          resolution=Resolution(decision="match", matched_id=e["theo"].id))
    out = run(user, entities=[m(e["dev"].id, "Dev Patel"), new("n1", "Arjun"), theo],
              links=[lk(e["dev"].id, "related_to", "n1", attributes={"relation": "son"}),
                     lk(e["dev"].id, "member_of", e["league"].id, "maybe", 0.5, claim=True)],
              invalidations=[Invalidation(link_id=ls["rail"].id, action="close", at="2026-09", reason="left")])
    assert len(review.unconfirmed(user).proposals) == 1 and review.pending(user).proposals == []   # the claim
    u = review.undo_proposal(user, out["proposal_id"])
    assert len(u.retracted_link_ids) == 2 and u.reopened_link_ids == [ls["rail"].id]
    assert len(u.hidden_entity_ids) == 1 and u.removed_attributes == ["Theo Brooks.job"]
    assert review.unconfirmed(user).proposals == [] and len(u.withdrawn_proposal_ids) == 1
    dev = node(user, e["dev"].id)
    assert next(l for l in dev.links if l.id == ls["rail"].id).valid_to is None
    assert all(l.status == Status.retracted for l in dev.links if l.id not in (ls["rail"].id, ls["acme"].id))
    assert "job" not in node(user, e["theo"].id).attributes
    assert review.undo_proposal(user, out["proposal_id"]).status == "undone"            # repeat: no change


def test_switching_auto_confirm_off_keeps_whole_proposals_waiting(user, world, monkeypatch):
    e, _ = world
    real = config.get
    monkeypatch.setattr(config, "get", lambda *k, default=None, **kw: False if k == ("auto_confirm", "enabled")
                        else real(*k, default=default, **kw))
    from kb.extract import extract
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[_src(user)], created_at=NOW,
                 entities=[m(e["dev"].id, "Dev Patel"), new("n1", "Arjun")],
                 links=[lk(e["dev"].id, "related_to", "n1")])
    review.save_proposal(user, p)
    extract.after_resolution(user, p)
    assert [x.id for x in review.pending(user).proposals] == [p.id]


def test_owners_own_corrections_apply_at_once(user, world):
    """D-030 item 9: 'Actually Theo moved from Dallas, not Austin' in the owner's own note replaces the value."""
    e, _ = world
    theo = ProposedEntity(ref=e["theo"].id, type="person", name="Theo Brooks", attributes={"city": "Dallas"},
                          resolution=Resolution(decision="match", matched_id=e["theo"].id))
    out = run(user, entities=[theo], flags=["owner_note"])
    t = node(user, e["theo"].id)
    assert t.free_attributes["city"] == "Dallas" and t.claims is None and review.pending(user).proposals == []
    assert t.free_attributes["_history"]["city"][0]["value"] == "Austin"
    review.undo_proposal(user, out["proposal_id"])
    assert node(user, e["theo"].id).free_attributes["city"] == "Austin"


def test_owner_note_is_recognised(user, world):
    from kb.extract import extract
    from kb.tasks.models import LLMTask
    from tests.conftest import NOW as now
    base = {"source": {"id": "01a14648-da2e-7255-9722-de4f676ef53f", "channel": "chat", "author": None,
                       "reference_date": {"date": "2026-10-16", "weekday": "Friday"}, "text": "x"},
            "me": None, "candidates": []}
    mk = lambda inp: LLMTask(id=uuid7(), user_id=user, kind="extract", instructions="", prompt_version="1",
                             input=inp, output_schema={}, parent_ref={"source_ids": [inp["source"]["id"]]},
                             created_at=now)
    empty = {"entities": [], "links": [], "invalidations": [], "events": [], "no_facts_reason": "x"}
    assert "owner_note" in extract.to_proposal(mk(base), empty).flags
    slack = {**base, "source": {**base["source"], "channel": "slack", "author": {"name": "Ana"}}}
    assert "owner_note" not in extract.to_proposal(mk(slack), empty).flags


def test_a_full_name_replaces_a_first_name(user, world, emb):
    lena = ent("person", "Lena")
    commit(cs(entities_upsert=[lena]), embedder=emb)
    pe_ = ProposedEntity(ref=lena.id, type="person", name="Lena Park", resolution=Resolution(decision="match",
                                                                                             matched_id=lena.id))
    run(user, entities=[pe_])
    n = node(user, lena.id)
    assert n.name == "Lena Park" and n.aliases == ["Lena"]


# ---- D-036 item 1: a name the AI gives an entry that is another entry's name ----

def test_another_entrys_name_is_not_added_and_the_pair_waits_as_a_possible_duplicate(user, world):
    e, _ = world
    theo = m(e["theo"].id, "Theo Brooks")
    theo.aliases = ["Dev Patel", "T"]
    run(user, entities=[theo])
    assert node(user, e["theo"].id).aliases == ["T"]
    w = waiting(user)
    q = w["merge:merge_candidate,name_taken"]
    assert {q.target["keep_id"], q.target["drop_id"]} == {e["theo"].id, e["dev"].id}
    # the owner says they are different: the name is still not reused, and nothing is asked again
    review.reject_merge(user, e["theo"].id, e["dev"].id, "different people")
    run(user, entities=[theo])
    assert node(user, e["theo"].id).aliases == ["T"]
    assert not [x for x in review.pending(user).proposals if x.kind == "merge"]


def test_a_name_taken_by_an_entry_of_another_type_is_dropped_without_asking(user, world):
    e, _ = world
    theo = m(e["theo"].id, "Theo Brooks")
    theo.aliases = ["Acme"]
    run(user, entities=[theo])
    assert node(user, e["theo"].id).aliases == []
    assert not [x for x in review.pending(user).proposals if x.kind == "merge"]


def test_the_last_part_of_a_dotted_name_counts_as_the_name(user, world, emb):
    cpid = ent("table", "main.revenue.agg_reward_metrics_cpid_v1")
    commit(cs(entities_upsert=[cpid]), embedder=emb)
    cube = new("c1", "main.revenue.agg_reward_metrics_cube_v1", "table")
    cube.aliases = ["agg_reward_metrics_cpid_v1", "reward cube"]
    out = run(user, entities=[cube])
    nid = next(iter(review.load_proposal(context.ctx(user), out["proposal_id"]).outcome["ref_ids"].values()))
    assert node(user, nid).aliases == ["reward cube"]
    q = waiting(user)["merge:merge_candidate,name_taken"]
    assert q.target == {"keep_id": cpid.id, "drop_id": nid,
                        "reason": "also called 'agg_reward_metrics_cpid_v1', which is the other entry's name"}


# ---- D-036 item 4: claims grouped by thread, decided a group at once ----

def test_claims_are_grouped_by_thread_and_a_group_is_decided_at_once(user, world):
    e, _ = world
    t1, t2, solo = ingest(user, [
        RawItem(channel="slack", context_ref="T-1", text="I think Dev joined the Tuesday league"),
        RawItem(channel="slack", context_ref="T-1", text="Theo probably works at Acme now"),
        RawItem(text="maybe Dev works at Acme")]).items
    run(user, source=t1.source_id, entities=[m(e["dev"].id, "Dev Patel")],
        links=[lk(e["dev"].id, "member_of", e["league"].id, "I think Dev joined", 0.6, claim=True)])
    run(user, source=t2.source_id, entities=[m(e["theo"].id, "Theo Brooks")],
        links=[lk(e["theo"].id, "works_at", e["acme"].id, "Theo probably works at Acme", 0.6, claim=True)])
    run(user, source=solo.source_id, entities=[m(e["dev"].id, "Dev Patel")],
        links=[lk(e["dev"].id, "member_of", e["rail"].id, "maybe Dev works", 0.5, claim=True)])
    g = review.claim_groups(user)
    assert g.total == 3 and sorted(len(x.claims) for x in g.groups) == [1, 2]
    thread = next(x for x in g.groups if x.key == "slack:T-1")
    assert thread.title == "I think Dev joined the Tuesday league" and set(thread.source_ids) == {t1.source_id,
                                                                                                   t2.source_id}
    ids = [c.id for c in thread.claims]
    out = review.decide_claims(user, [*ids, "not-a-proposal"], accept=True)
    assert out.confirmed == ids and out.skipped[0]["id"] == "not-a-proposal"
    assert {l.status for l in node(user, e["theo"].id).links if l.type == "works_at"} == {Status.confirmed}
    again = review.decide_claims(user, ids, accept=False)                  # already decided: skipped, not undone
    assert again.rejected == [] and len(again.skipped) == 2
    [rest] = review.claim_groups(user).groups
    review.decide_claims(user, [c.id for c in rest.claims], accept=False, reason="not true")
    assert review.claim_groups(user).total == 0
    assert all(l.status == Status.retracted for l in node(user, e["dev"].id).links
               if l.to_id == e["rail"].id and l.type == "member_of")


def test_a_slack_thread_group_is_titled_by_its_channel_and_what_was_asked(user, world):
    e, _ = world
    text = ("[#cdm_support] thread started 2026-10-07 by @Sam\nsource: slack C1 / 17913\n\n"
            "@Sam: Is Dev in the Tuesday league?\n@Ana: I think he joined last month.")
    [item] = ingest(user, [RawItem(channel="slack", context_ref="C1/17913", text=text)]).items
    run(user, source=item.source_id, entities=[m(e["dev"].id, "Dev Patel")],
        links=[lk(e["dev"].id, "member_of", e["league"].id, "I think he joined", 0.6, claim=True)])
    [g] = review.claim_groups(user).groups
    assert g.title == "#cdm_support · @Sam: Is Dev in the Tuesday league?"
    assert g.preview == "@Ana: I think he joined last month."
