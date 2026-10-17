"""Step 6: review tools, capture, feed, schema proposals, corrections, stubs (plan 2.5, 2.11)."""
import anyio
import pytest

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.ids import uuid7
from kb.schema.models import Invalidation, Proposal, ProposedEntity, ProposedLink, Resolution
from kb.store import git, names, nodes
from kb.store import feed as feed_mod
from kb.store.commit import commit
from tests.conftest import NOW, cs, ent, link
from tests.unit.api.test_mcp import _session, server_url  # noqa: F401


@pytest.fixture(autouse=True)
def exports(tmp_path, monkeypatch):
    monkeypatch.setenv("KB_EXPORTS_DIR", str(tmp_path / "exports"))


def _source(api, text):
    return api.post("/api/capture", json={"text": text, "channel": "email"}).json()["source_id"]


def _proposal(api, emb, user="u1"):
    """An extraction proposal as Phase 4 will produce: a new person, a match, a new fact and a closed old fact."""
    dev, freight = ent("person", "Dev"), ent("organization", "Freight company")
    old = link(dev, "works_at", freight)
    commit(cs(entities_upsert=[dev, freight], links_upsert=[old]), embedder=emb)
    sid = _source(api, "Dev mentioned his daughter Mia just started kindergarten. He left the freight company in July.")
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW, confidence=0.9, flags=["new_entity"],
                 entities=[ProposedEntity(ref="e1", type="person", name="Dev", resolution=Resolution(decision="match", matched_id=dev.id)),
                           ProposedEntity(ref="e2", type="person", name="Mia", resolution=Resolution(decision="new"))],
                 links=[ProposedLink(from_ref="e1", type="related_to", to_ref="e2", attributes={"relation": "daughter"},
                                     evidence="Dev mentioned his daughter Mia", confidence=0.95)],
                 invalidations=[Invalidation(link_id=old.id, action="close", at="2026-07", reason="left in July")],
                 prompt_version="extract-1", model="claude-test", executor="client")
    commit(cs(proposals_update=[p], reason="extract"), embedder=emb)
    return p, dev, freight, old, sid


# ---------------------------------------------------------------- capture
def test_capture_and_duplicate(api, user):
    a = api.post("/api/capture", json={"text": "hello world", "channel": "chat"}).json()
    assert a["tier"] == "inbox" and not a["duplicate"]
    assert [(t["kind"], t["status"]) for t in a["tasks"]] == [("triage", "claimed")] and a["how_to"]
    b = api.post("/api/capture", json={"text": "hello world"}).json()
    assert b["duplicate"] and b["source_id"] == a["source_id"] and b["tasks"] == []     # no second task
    assert (ContentPaths.for_user(user).inbox / f"{a['source_id']}.json").exists()
    assert api.post("/api/capture", json={"text": ""}).status_code == 422


# ---------------------------------------------------------------- pending / get_proposal / confirm
def test_pending_and_get_proposal(api, emb):
    p, *_ = _proposal(api, emb)
    j = api.get("/api/proposals").json()
    assert j["totals"] == {"open": 1, "by_flag": {"new_entity": 1}, "unconfirmed_claims": 0}
    item = j["proposals"][0]
    assert item["id"] == p.id and item["source_channel"] == "email" and "Dev, Mia" in item["summary_line"]
    assert api.get("/api/proposals", params={"flags": ["retraction"]}).json()["proposals"] == []
    g = api.get(f"/api/proposals/{p.id}").json()
    span = g["sources"][0]["evidence_spans"][0]
    assert g["sources"][0]["text"][span["start"]:span["end"]] == "Dev mentioned his daughter Mia"


def test_confirm_applies_and_is_idempotent(api, emb, kp, user):
    p, dev, freight, old, sid = _proposal(api, emb)
    r = api.post(f"/api/proposals/{p.id}/confirm", json={}).json()
    assert r["status"] == "confirmed" and len(r["created_entity_ids"]) == 1 and r["closed_link_ids"] == [old.id]
    mia = nodes.load_node(kp, r["created_entity_ids"][0])
    d = nodes.load_node(kp, dev.id)
    rel = next(l for l in d.links if l.type == "related_to")
    assert rel.to_id == mia.id and rel.attributes == {"relation": "daughter"} and rel.provenance[0].source_id == sid
    assert rel.provenance[0].model == "claude-test" and rel.provenance[0].executor == "client"
    assert next(l for l in d.links if l.id == old.id).valid_to == "2026-07"
    assert next(l for l in nodes.load_node(kp, freight.id).links if l.id == old.id).valid_to == "2026-07"  # both ends
    assert git.log(kp.root, 1)[0]["message"] == f"user: {p.id}"
    assert src_mod.load(ContentPaths.for_user(user), sid).tier == "archive"
    again = api.post(f"/api/proposals/{p.id}/confirm", json={}).json()
    assert again["created_entity_ids"] == r["created_entity_ids"] and again["git_sha"] == r["git_sha"]
    ops = [e.op for e in feed_mod.read_feed(kp.feed)]
    assert "proposal.confirmed" in ops and "link.closed" in ops
    assert names.lookup(kp, "mia")[0].id == mia.id


def test_confirm_with_edits(api, emb, kp):
    p, dev, *_ = _proposal(api, emb)
    r = api.post(f"/api/proposals/{p.id}/confirm",
                 json={"edits": {"entities": {"e2": {"name": "Mia Patel"}}, "invalidations": {"0": {"drop": True}}}}).json()
    assert nodes.load_node(kp, r["created_entity_ids"][0]).name == "Mia Patel" and r["closed_link_ids"] == []
    bad = api.post(f"/api/proposals/{p.id}/confirm", json={"edits": {"entities": {"zz": {"name": "x"}}}})
    assert bad.status_code == 200                                  # already confirmed: edits ignored, same result


def test_confirm_merge_candidate_conflict_and_reject(api, emb, kp, user):
    p, dev, *_ = _proposal(api, emb)
    p2 = p.model_copy(update={"id": uuid7(), "entities": [p.entities[0], p.entities[1].model_copy(update={
        "resolution": Resolution(decision="merge_candidate", candidates=[(dev.id, 0.8)])})]})
    commit(cs(proposals_update=[p2]), embedder=emb)
    r = api.post(f"/api/proposals/{p2.id}/confirm", json={})
    assert r.status_code == 409 and "merge()" in r.json()["error"]["hint"]
    rej = api.post(f"/api/proposals/{p2.id}/reject", json={"reason": "wrong person"}).json()
    assert rej["status"] == "rejected" and rej["test_case_id"]
    assert (kp.record_dir("tests") / f"{rej['test_case_id']}.json").exists()
    assert rej["archived_source_ids"] == []                       # the first proposal on that source is still open
    assert api.post(f"/api/proposals/{p2.id}/confirm", json={}).status_code == 409


# ---------------------------------------------------------------- merge / reject_merge / split
def test_merge(api, emb, kp):
    keep, drop = ent("person", "Dev", attributes={"job": "driver"}), ent("person", "Devin", aliases=["D"],
                                                                         attributes={"job": "pilot"})
    league, org = ent("group", "Tuesday league"), ent("organization", "Rail Co")
    same1, same2 = link(keep, "member_of", league), link(drop, "member_of", league)       # identical facts
    self_l = link(keep, "knows", drop)
    moved = link(drop, "works_at", org)
    commit(cs(entities_upsert=[keep, drop, league, org], links_upsert=[same1, same2, self_l, moved]), embedder=emb)
    r = api.post("/api/merge", json={"keep_id": keep.id, "drop_id": drop.id, "reason": "same person"}).json()
    assert (r["moved_link_count"], r["deduplicated_link_count"], r["removed_self_link_count"]) == (1, 1, 1)
    k = nodes.load_node(kp, keep.id)
    assert {l.id for l in k.links} == {same1.id, moved.id}
    assert len(next(l for l in k.links if l.id == same1.id).provenance) == 2
    assert set(k.aliases) == {"Devin", "D"} and k.free_attributes["_merge_conflicts"]["job"] == ["driver", "pilot"]
    assert {l.id for l in nodes.load_node(kp, league.id).links} == {same1.id}
    assert next(l for l in nodes.load_node(kp, org.id).links).from_id == keep.id
    assert api.get(f"/api/nodes/{drop.id}").json()["redirected_from"] == drop.id
    assert names.lookup(kp, "devin")[0].id == keep.id
    assert api.post("/api/merge", json={"keep_id": keep.id, "drop_id": drop.id}).status_code == 409
    assert api.post("/api/merge", json={"keep_id": keep.id, "drop_id": league.id}).status_code == 409   # types differ


def test_reject_merge_supersedes(api, emb):
    p, dev, *_ = _proposal(api, emb)
    other = ent("person", "Devon")
    commit(cs(entities_upsert=[other]), embedder=emb)
    p2 = p.model_copy(update={"id": uuid7(), "entities": [p.entities[1].model_copy(update={
        "resolution": Resolution(decision="merge_candidate", candidates=[(other.id, 0.8)])})], "links": [],
        "invalidations": []})
    commit(cs(proposals_update=[p2]), embedder=emb)
    r = api.post("/api/reject_merge", json={"a_id": dev.id, "b_id": other.id, "reason": "different people"}).json()
    assert r["superseded_proposal_ids"] == [p2.id]
    assert api.get(f"/api/proposals/{p2.id}").json()["proposal"]["status"] == "superseded"


def test_split(api, emb, kp):
    sam = ent("person", "Sam", aliases=["Sammy", "Sam O"])
    club, acme = ent("group", "Running club"), ent("organization", "Acme")
    l1, l2 = link(sam, "member_of", club), link(sam, "works_at", acme)
    commit(cs(entities_upsert=[sam, club, acme], links_upsert=[l1, l2]), embedder=emb)
    r = api.post("/api/split", json={"node_id": sam.id, "new_name": "Sam Herrick", "move_link_ids": [l2.id],
                                     "move_aliases": ["Sam O"]}).json()
    new = nodes.load_node(kp, r["new_id"])
    assert [l.id for l in new.links] == [l2.id] and new.aliases == ["Sam O"]
    s = nodes.load_node(kp, sam.id)
    assert [l.id for l in s.links] == [l1.id] and s.aliases == ["Sammy"]
    assert next(iter(nodes.load_node(kp, acme.id).links)).from_id == new.id
    assert "entity.split" in [e.op for e in feed_mod.read_feed(kp.feed)]
    assert api.post("/api/split", json={"node_id": sam.id, "new_name": "x", "move_link_ids": ["nope"]}).status_code == 422


# ---------------------------------------------------------------- schema / correct
def test_schema_propose_and_confirm(api, emb, kp):
    change = {"add_entity_type": {"name": "vehicle", "attributes": {"plate": "string"}}}
    r = api.post("/api/schema/propose", json={"change": change, "reason": "cars come up a lot"}).json()
    again = api.post("/api/schema/propose", json={"change": change}).json()
    assert again["joined_existing"] and again["proposal_id"] == r["proposal_id"]          # D-015: one approval
    assert api.get("/api/proposals", params={"flags": ["new_entity_type"]}).json()["totals"]["open"] == 1
    assert api.post(f"/api/proposals/{r['proposal_id']}/confirm", json={}).json()["status"] == "confirmed"
    assert "vehicle" in api.get("/api/schema").json()["entity_types"]
    commit(cs(entities_upsert=[ent("vehicle", "Van", attributes={"plate": "AB1"})]), embedder=emb)
    bad = api.post("/api/schema/propose", json={"change": {"add_link_type": {"name": "x", "from": ["nope"], "to": ["person"]}}})
    assert bad.status_code == 422
    two = api.post("/api/schema/propose", json={"change": {"add_entity_type": {"name": "a"}, "add_link_type": {}}})
    assert two.status_code == 422


def test_correct_attribute(api, emb, kp):
    dev = ent("person", "Dev", attributes={"job": "driver"})
    commit(cs(entities_upsert=[dev]), embedder=emb)
    r = api.post("/api/correct", json={"node_id": dev.id, "text": "job=nurse"}).json()
    assert r["status"] == "open"
    api.post(f"/api/proposals/{r['proposal_id']}/confirm", json={})
    d = nodes.load_node(kp, dev.id)
    assert d.attributes["job"] == "nurse" and d.free_attributes["_history"]["job"][0]["value"] == "driver"
    nr = api.post("/api/correct", json={"node_id": dev.id, "text": "actually he moved to Denver"})
    assert nr.status_code == 501 and nr.json()["error"]["code"] == "not_ready"


# ---------------------------------------------------------------- feed / query_schema / export / stubs
def test_feed_query_schema_export_and_stubs(api, emb, tmp_path):
    commit(cs(entities_upsert=[ent("person", f"p{i}") for i in range(3)]), embedder=emb)
    f = api.get("/api/feed", params={"limit": 2}).json()
    assert len(f["entries"]) == 2 and f["next_since_seq"] == 2
    assert api.get("/api/feed", params={"since_seq": 2}).json()["entries"][0]["seq"] == 3
    _source(api, "x")
    assert api.get("/api/feed", params={"area": "content"}).json()["entries"][0]["op"] == "source.created"
    qs = api.get("/api/query_schema").json()
    assert len(qs["examples"]) == 4 and "person" in qs["entity_types"]
    ex = api.post("/api/export").json()
    assert ex["size_bytes"] > 0 and ex["path"].startswith(str(tmp_path))
    for path, body in [("/api/ask", {"question": "q"}), ("/api/search", {"question": "q"}),
                       ("/api/retrieve", {"plan": {"question": "q"}}), ("/api/ask_structured", {"plan": {"question": "q"}})]:
        r = api.post(path, json=body)
        assert r.status_code == 501 and r.json()["error"]["code"] == "not_ready"
    assert api.delete(f"/api/nodes/{uuid7()}").status_code == 501


def test_review_over_mcp(server_url, emb):  # noqa: F811
    from fastapi.testclient import TestClient
    from kb.api.app import create_app
    p, *_ = _proposal(TestClient(create_app()), emb)

    async def go(s):
        pend = await s.call_tool("pending", {})
        conf = await s.call_tool("confirm", {"id": p.id})
        tools = {t.name: t for t in (await s.list_tools()).tools}
        return pend, conf, tools
    pend, conf, tools = anyio.run(_session, server_url, go)
    assert pend.structured_content["proposals"][0]["id"] == p.id
    assert not conf.is_error and conf.structured_content["status"] == "confirmed"
    assert tools["merge"].annotations.destructive_hint is True and tools["pending"].annotations.read_only_hint is True
