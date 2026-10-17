"""Phase 4 step 6: propose_facts, reextract, the learn task (plan 4.9, 4.10, D-021, D-030 item 8)."""
import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.extract import direct
from kb.ingest.raw import RawItem
from kb.services import context, review
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel"), "devin": ent("person", "Devin Shah"),
         "league": ent("group", "Tuesday league")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _msg(user, text):
    return ingest(user, [RawItem(channel="email", text=text)]).items[0].source_id


def L(f, t, evidence, type_="related_to", conf=0.95, **attrs):
    return {"from_ref": f, "type": type_, "to_ref": t, "attributes": [{"key": k, "value": v} for k, v in attrs.items()],
            "valid_from": None, "valid_to": None, "when_text": None, "evidence": evidence, "confidence": conf}


def E(ref, name, **kw):
    return {"ref": ref, "existing_id": None, "type": "person", "name": name, "aliases": [], "attributes": [],
            "possible_same_as": [], "same_as_reason": None, **kw}


def R(entities=(), links=(), invalidations=(), events=()):
    return {"entities": list(entities), "links": list(links), "invalidations": list(invalidations),
            "events": list(events), "no_facts_reason": None}


def test_propose_facts_goes_through_the_same_path(user, world):
    e = world
    sid = _msg(user, "His son Arjun is starting school. Lunch was great, thanks!")
    out = direct.propose_facts(user, sid, R([E("n1", "Arjun")], [
        L(e["dev"].id, "n1", "His son Arjun", relation="son"),           # Dev is not named: the caller knows him
        L(e["dev"].id, "n1", "Arjun is Dev's son", relation="son")]),    # not a quote: dropped
        model="claude-test")
    assert out.status == "auto_applied" and len(out.created_link_ids) == 1
    assert [n["rule"] for n in out.notes] == ["evidence_not_in_message"]
    p = review.load_proposal(context.ctx(user), out.proposal_id)
    assert p.origin == "user" and p.executor == "client" and p.model == "claude-test"
    assert src_mod.load(ContentPaths.for_user(user), sid).tier == "archive"
    dev = nodes.load_node(KnowledgePaths.for_user(user), e["dev"].id)
    assert dev.summary == "Person. son: Arjun."


def test_propose_facts_rejects_what_it_cannot_check(user, world):
    sid = _msg(user, "Dev's son Arjun.")
    with pytest.raises(KbError, match="not a known entry"):
        direct.propose_facts(user, sid, R(links=[L("01a14648-da2e-7255-9722-de4f676ef53f", world["dev"].id, "x")]))
    with pytest.raises(KbError, match="facts rejected"):
        direct.propose_facts(user, sid, {"entities": "nope"})
    with pytest.raises(KbError, match="not a current fact"):
        direct.propose_facts(user, sid, R(invalidations=[{"link_id": "01a14648-da2e-7255-9722-de4f676ef53f",
                                                         "action": "retract", "at": None, "evidence": "x"}]))


def test_propose_facts_hands_back_a_duplicate_check(user, world):
    e = world
    sid = _msg(user, "Devi joined the Tuesday league.")
    out = direct.propose_facts(user, sid, R([E("n1", "Devi")], [
        L("n1", e["league"].id, "Devi joined the Tuesday league", type_="member_of")]))
    assert out.status == "open" and [t.kind for t in out.follow_up_tasks] == ["dedupe"] and out.how_to


def test_reextract_does_not_double_count(user, world):
    e = world
    sid = _msg(user, "Dev's son Arjun is six.")
    result = R([E("n1", "Arjun")], [L(e["dev"].id, "n1", "Dev's son Arjun", relation="son")])
    direct.propose_facts(user, sid, result)
    t = direct.reextract(user, sid)
    assert t.kind == "extract" and t.status == "claimed" and t.parent_ref["reextract"]
    arjun = next(c["id"] for c in t.input["candidates"] if c["name"] == "Arjun")
    task_svc.submit_task(user, t.id, R(links=[L(e["dev"].id, arjun, "Dev's son Arjun", relation="son")]))
    dev = nodes.load_node(KnowledgePaths.for_user(user), e["dev"].id)
    [son] = [l for l in dev.links if l.type == "related_to"]
    assert len(son.provenance) == 1                                   # the same message: not a second source


def test_learn_from_cited_passages_once(user, world):
    e = world
    text = "Some unrelated chatter about lunch.\n" * 30 + "By the way, Dev Patel's daughter is Maya.\n"
    sid = _msg(user, text)
    s = src_mod.load(ContentPaths.for_user(user), sid)
    from kb.content.chunks import passages
    cited = [p.chunk_id for p in passages(s) if "Maya" in p.text]
    t = direct.create_learn_task(user, sid, cited, "What is Dev's daughter's name?", [e["dev"].id])
    assert t.kind == "learn" and "Maya" in t.input["source"]["text"] and len(t.input["source"]["text"]) < len(text) / 2
    assert t.input["question"] and t.input["candidates"][0]["id"] == e["dev"].id
    [t] = task_svc.next_tasks(user, ["learn"]).tasks
    task_svc.submit_task(user, t.id, R([E("n1", "Maya")], [L(e["dev"].id, "n1", "Dev Patel's daughter is Maya",
                                                             relation="daughter")]))
    [p] = [x for x in review._all_proposals(context.ctx(user)) if x.origin == "answer"]
    assert p.status == "auto_applied"
    assert direct.create_learn_task(user, sid, cited, "again?") is None             # each passage once


def test_tools_over_rest(api, world):
    e = world
    sid = _msg(api.user if hasattr(api, "user") else "u1", "Dev's son Arjun.")
    r = api.post(f"/api/messages/{sid}/facts", json={"result": R([E("n1", "Arjun")], [
        L(e["dev"].id, "n1", "Dev's son Arjun", relation="son")])})
    assert r.status_code == 200 and r.json()["status"] == "auto_applied"
    t = api.post(f"/api/messages/{sid}/reextract").json()["tasks"][0]
    assert t["kind"] == "extract"
