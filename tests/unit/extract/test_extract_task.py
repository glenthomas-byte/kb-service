"""Phase 4 step 1: the extract task — follow-up of triage, its input, whole-result checks, result → proposal."""
from datetime import datetime, timezone

import pytest

from kb.extract import extract
from kb.ingest.raw import RawItem
from kb.services import context, misc, review
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.schema.models import Status
from tests.conftest import cs, ent, link

NOTE = "Dev told me his son Arjun starts at Lincoln Elementary next Monday. I think Arjun is 6."


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "me": ent("person", "Glen Thomas", aliases=["me"]),
         "freight": ent("organization", "Freight Company"), "rail": ent("organization", "Rail Company"),
         "acme": ent("organization", "Acme"), "austin": ent("place", "Austin")}
    ls = {"freight": link(e["dev"], "works_at", e["freight"], valid_from="2026-07"),
          "rail": link(e["dev"], "works_at", e["rail"], valid_from="2024-01", valid_to="2026-06"),
          "acme": link(e["dev"], "works_at", e["acme"], valid_from="2019", valid_to="2020"),
          "austin": link(e["dev"], "lives_in", e["austin"], ended_by="2026-08-11"),     # "just moved here from Austin"
          "wrong": link(e["dev"], "member_of", e["rail"], status=Status.retracted)}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    return e, ls


def _extract_task(user, text=NOTE, **cap):
    out = misc.capture(user, text, **cap)
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "fact", "domain": "family",
                      "mentions": [], "priority": "normal", "reason": "a fact"}]}
    r = task_svc.submit_task(user, t.id, tri, model="test")
    [x] = r.follow_up_tasks
    return out.source_id, x


def _result(**over):
    r = {"entities": [], "links": [], "invalidations": [], "events": [], "no_facts_reason": None}
    r.update(over)
    return r


def test_kept_message_gets_an_extract_task_with_context(user, world):
    e, ls = world
    sid, t = _extract_task(user)
    assert t.kind == "extract" and t.status == "claimed" and t.parent_ref == {"source_ids": [sid]}
    inp = t.input
    assert inp["source"]["id"] == sid and inp["source"]["domain"] == "family"
    assert set(inp["source"]["reference_date"]) == {"date", "weekday"}
    assert inp["me"]["id"] == e["me"].id
    dev = next(c for c in inp["candidates"] if c["id"] == e["dev"].id)                 # from the name "Dev"
    facts = {f["link_id"]: f for f in dev["facts"]}
    assert ls["freight"].id in facts and ls["rail"].id in facts                       # current + ended
    assert ls["acme"].id in facts and ls["wrong"].id not in facts                     # retracted left out
    assert ls["austin"].id in facts                     # ended by a message's date: "never true" can reach it (D-036 2)
    assert [f.get("ended") for f in (facts[ls[k].id] for k in ("freight", "rail", "austin"))] == [None, True, True]
    assert facts[ls["austin"].id]["ended_by"] == "2026-08-11"
    assert facts[ls["freight"].id]["to"] == "Freight Company"
    assert "works_at" in inp["schema"]["link_types"] and "unclassified" not in inp["schema"]["entity_types"]
    assert "DATA" in t.instructions and "exact quote" in t.instructions


@pytest.mark.parametrize("bad, why", [
    (dict(entities=[{"ref": "x", "existing_id": "01a14648-da2e-7255-9722-de4f676ef53f", "type": "person",
                     "name": "X", "aliases": [], "attributes": [], "possible_same_as": [], "same_as_reason": None}]),
     "not a candidate id"),
    (dict(links=[{"from_ref": "n9", "type": "related_to", "to_ref": "n8", "attributes": [], "valid_from": None,
                  "valid_to": None, "when_text": None, "evidence": "his son Arjun", "confidence": 0.9}]),
     "neither an entity ref nor a candidate id"),
    (dict(invalidations=[{"link_id": "01a14648-da2e-7255-9722-de4f676ef53f", "action": "retract", "at": None,
                          "evidence": "x"}]), "not a fact shown"),
])
def test_whole_result_checks(user, world, bad, why):
    _, t = _extract_task(user)
    with pytest.raises(KbError, match=why):
        task_svc.submit_task(user, t.id, _result(**bad))


def test_result_becomes_a_proposal_that_can_be_confirmed(user, world):
    e, ls = world
    sid, t = _extract_task(user)
    me = e["me"].id
    result = _result(
        entities=[{"ref": "n1", "existing_id": None, "type": "person", "name": "Arjun Patel", "aliases": ["Arjun"],
                   "attributes": [{"key": "age", "value": "6"}], "possible_same_as": [], "same_as_reason": None},
                  {"ref": "n2", "existing_id": None, "type": "organization", "name": "Lincoln Elementary",
                   "aliases": [], "attributes": [], "possible_same_as": [], "same_as_reason": None}],
        links=[{"from_ref": e["dev"].id, "type": "related_to", "to_ref": "n1", "attributes": [
                    {"key": "relation", "value": "son"}], "valid_from": None, "valid_to": None, "when_text": None,
                "evidence": "his son Arjun", "confidence": 0.97},
               {"from_ref": "n1", "type": "member_of", "to_ref": "n2", "attributes": [], "valid_from": "2026-10-19",
                "valid_to": None, "when_text": "next Monday", "evidence": "starts at Lincoln Elementary next Monday",
                "confidence": 0.9}],
        events=[{"kind": "encounter", "occurred_on": "2026-10-16", "when_text": None,
                 "participants": [me, e["dev"].id], "context_ref": None}])
    r = task_svc.submit_task(user, t.id, result, model="claude-test")
    assert r.status == "done"
    assert review.pending(user).proposals == []                                      # ordinary facts: stored at once;
    [claim] = review.unconfirmed(user).proposals
    assert claim.kind == "claim" and claim.flags == ["claim", "detail"]              # the unquoted age waits
    [p] = [x for x in review._all_proposals(context.ctx(user)) if x.kind == "extraction"]
    assert p.status == "auto_applied" and p.decided_by == "auto"
    full = review.get_proposal(user, p.id).proposal
    assert full["source_ids"] == [sid] and full["model"] == "claude-test" and full["executor"] == "client"
    kinds = {x["ref"]: x["resolution"]["decision"] for x in full["entities"]}
    assert kinds == {"n1": "new", "n2": "new", e["dev"].id: "match", me: "match"}   # candidate ids used directly
    assert full["links"][1]["when_text"] == "next Monday"
    out = review.confirm(user, p.id)                                                 # repeat: same outcome
    kp = KnowledgePaths.for_user(user)
    arjun = nodes.load_node(kp, next(i for i in out.created_entity_ids if nodes.load_node(kp, i).name == "Arjun Patel"))
    assert arjun.aliases == ["Arjun"] and arjun.claims["age"][0].value == "6"   # no quote ("I think"): a claim
    dev = nodes.load_node(kp, e["dev"].id)
    assert any(l.type == "related_to" and l.to_id == arjun.id for l in dev.links)


def test_no_facts_and_bulk_follow_ups(user, world):
    _, t = _extract_task(user, text="ok thanks, see you then")
    task_svc.submit_task(user, t.id, _result(no_facts_reason="nothing lasting"))
    [p] = [x for x in review._all_proposals(context.ctx(user)) if x.kind == "extraction"]
    assert "no_facts" in p.flags and p.status == "auto_applied" and review.pending(user).proposals == []
    # bulk: 10 kept messages → 10 extract tasks; 3 handed back, 7 wait
    r = ingest(user, [RawItem(channel="slack", text=f"Dev moved team number {i}") for i in range(10)])
    [tri] = task_svc.next_tasks(user, ["triage"]).tasks
    res = {"items": [{"source_id": i["source"]["id"], "relevant": True, "kind": "fact", "domain": "work",
                      "mentions": [], "priority": "normal", "reason": "x"} for i in tri.input["items"]]}
    out = task_svc.submit_task(user, tri.id, res)
    assert len(out.follow_up_tasks) == 3 and all(f.kind == "extract" for f in out.follow_up_tasks)
    assert task_svc.task_summary(user).open["extract"] == {"waiting": 7, "claimed": 3}


def test_checks_run_on_submit_and_claims_are_stored_unconfirmed(user, world):
    e, ls = world
    sid, t = _extract_task(user, text="I think Dev works at Acme now. Dev starts there next Monday.")
    result = _result(links=[
        {"from_ref": e["dev"].id, "type": "works_at", "to_ref": e["acme"].id, "attributes": [],
         "valid_from": "2026-10-18", "valid_to": None, "when_text": "next Monday",
         "evidence": "I think Dev works at Acme now", "confidence": 0.9},
        {"from_ref": e["dev"].id, "type": "works_at", "to_ref": e["acme"].id, "attributes": [], "valid_from": None,
         "valid_to": None, "when_text": None, "evidence": "Dev is the CEO of Acme", "confidence": 0.99}])
    task_svc.submit_task(user, t.id, result)
    [p] = [x for x in review._all_proposals(context.ctx(user)) if x.kind == "extraction"]
    full = review.get_proposal(user, p.id).proposal
    assert {(n["rule"], n["action"]) for n in full["notes"]} >= {
        ("evidence_not_in_message", "dropped"), ("relative_date", "fixed"), ("hedged", "fixed"), ("uncertain", "claim")}
    from kb import timeutil
    from kb.extract import dates
    monday = dates.resolve("next Monday", timeutil.local_date(timeutil.now_utc()))   # from today, as the check does
    assert len(full["links"]) == 1 and full["links"][0]["valid_from"] == monday
    [claim] = review.unconfirmed(user).proposals                                     # the claim waits on its own
    assert claim.kind == "claim" and "unconfirmed" in claim.summary_line
    dev = nodes.load_node(KnowledgePaths.for_user(user), e["dev"].id)
    acme = [l for l in dev.links if l.to_id == e["acme"].id and l.valid_from == monday]
    assert len(acme) == 1 and acme[0].status == Status.proposed                     # a claim, not yet confirmed


def test_first_names_bring_up_known_people(user, world, emb):
    commit(cs(entities_upsert=[ent("person", "Tom Henderson")]), embedder=emb)
    _, t = _extract_task(user, text="Ran into Tom from next door at his practice.")
    assert "Tom Henderson" in {c["name"] for c in t.input["candidates"]}


def test_cards_show_every_detail_and_claims(user, world, emb):
    e, _ = world
    d = nodes.load_node(KnowledgePaths.for_user(user), e["dev"].id)
    from kb.schema.models import AttributeClaim
    from tests.conftest import NOW as now
    d = d.model_copy(update={"free_attributes": {"schema": "main.x", "_history": {}},
                             "claims": {"city": [AttributeClaim(value="Denver", source_id=e["dev"].id, recorded_at=now)]}})
    commit(cs(entities_upsert=[d]), embedder=emb)
    _, t = _extract_task(user)
    card = next(c for c in t.input["candidates"] if c["id"] == e["dev"].id)
    assert card["attributes"]["schema"] == "main.x" and "_history" not in card["attributes"]
    assert card["claims"] == {"city": ["Denver"]}


def test_cards_show_the_five_most_recent_ended_facts(user, world, emb):
    e, _ = world
    old = [link(e["dev"], "member_of", e["acme"], valid_from=f"{y}", valid_to=f"{y}") for y in range(2010, 2016)]
    commit(cs(links_upsert=old), embedder=emb)
    _, t = _extract_task(user)
    dev = next(c for c in t.input["candidates"] if c["id"] == e["dev"].id)
    ended = [f.get("valid_to") or f.get("ended_by") for f in dev["facts"] if f.get("ended")]
    assert ended == ["2026-08-11", "2026-06", "2020", "2015", "2014"]
