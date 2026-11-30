"""Step 2: read endpoints through HTTP (plan 2.11)."""
from datetime import timedelta

from fastapi.testclient import TestClient

from kb.store import links as links_mod
from kb.store import nodes
from kb.store.commit import commit
from tests.conftest import NOW, cs, ent, link, prov


def _seed(emb):
    dev, devin = ent("person", "Dev", summary="Plays in my Tuesday basketball league"), ent("person", "Devin")
    rail, freight = ent("organization", "Rail Company"), ent("organization", "Freight company")
    old = link(dev, "works_at", freight, valid_to="2026-07")
    new = link(dev, "works_at", rail, valid_from="2026-07")
    commit(cs(entities_upsert=[dev, devin, rail, freight], links_upsert=[old, new]), embedder=emb)
    return dev, devin, rail, freight, old, new


def test_find_methods_and_type(api, emb):
    dev, devin, *_ = _seed(emb)
    r = api.get("/api/find", params={"name": "dev", "type": "person"})
    assert r.status_code == 200
    m = r.json()["matches"]
    assert [(x["name"], x["method"]) for x in m[:2]] == [("Dev", "exact"), ("Devin", "prefix")]
    assert m[0]["label"].startswith("Plays in my Tuesday")


def test_find_vector_fallback(api, emb, kp):
    """With fewer than 3 name matches, meaning search fills in (embedder taught that the query means Dev)."""
    from kb.embed.fake import FakeEmbedder
    from kb.services import context
    dev, *_ = _seed(emb)
    e = nodes.load_node(kp, dev.id)
    sidecar = nodes.vector_text(e, {l.to_id: nodes.load_node(kp, l.to_id).name for l in e.links})

    class Taught(FakeEmbedder):
        def embed(self, texts):
            return super().embed([sidecar if t == "the basketball guy" else t for t in texts])
    context.set_embedder(Taught(384))
    m = api.get("/api/find", params={"name": "the basketball guy"}).json()["matches"]
    assert m and m[0]["method"] == "vector" and m[0]["id"] == dev.id
    assert api.get("/api/find", params={"name": "the basketball guy", "use_vectors": False}).json()["matches"] == []


def test_find_validation(api, emb):
    _seed(emb)
    r = api.get("/api/find", params={"name": "dev", "type": "spaceship"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation" and "schema_get" in r.json()["error"]["hint"]
    r = api.get("/api/find")
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation"


def test_get_node_filters_links(api, emb):
    dev, devin, rail, freight, old, new = _seed(emb)
    j = api.get(f"/api/nodes/{dev.id}").json()
    assert [l["to_id"] for l in j["entity"]["links"]] == [rail.id] and j["links_hidden"] == 1
    j = api.get(f"/api/nodes/{dev.id}", params={"include_closed_links": True}).json()
    assert {l["to_id"] for l in j["entity"]["links"]} == {rail.id, freight.id}
    assert j["provenance_summary"]["source_count"] == 2


def test_get_node_as_of(api, emb):
    dev, *_ = _seed(emb)
    before = (NOW - timedelta(days=1)).isoformat()
    j = api.get(f"/api/nodes/{dev.id}", params={"as_of": before, "include_closed_links": True}).json()
    assert j["entity"]["links"] == []                      # nothing was believed before it was recorded


def test_get_node_merged_redirect_and_missing(api, emb):
    dev, devin, *_ = _seed(emb)
    commit(cs(entities_upsert=[devin.model_copy(update={"tombstone": True, "merged_into": dev.id})]), embedder=emb)
    j = api.get(f"/api/nodes/{devin.id}").json()
    assert j["entity"]["id"] == dev.id and j["redirected_from"] == devin.id
    r = api.get("/api/nodes/01a14648-da2e-7255-9722-de4f676ef53f")
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found" and "find" in r.json()["error"]["hint"]


def test_schema_get(api):
    j = api.get("/api/schema").json()
    assert j["entity_types"]["person"]["origin"] == "base" and "related_to" in j["link_types"]


def test_local_mode_refuses_remote(api):
    from kb.api.app import create_app
    remote = TestClient(create_app(), client=("10.1.2.3", 5555))
    r = remote.get("/api/schema")
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


def test_openapi_operations_are_tools(api):
    paths = api.get("/openapi.json").json()["paths"]
    ops = {d["operationId"]: d for v in paths.values() for d in v.values()}
    assert {"find", "get_node", "schema_get"} <= set(ops)
    assert all(ops[n]["x-mcp"]["readOnlyHint"] for n in ("find", "get_node", "schema_get"))
    assert all("x-mcp" in d for d in ops.values())                  # every operation declares its annotations


def test_node_page_is_built_on_request(api, emb, kp):
    """The readable page (D-051): built from the record when asked for; no .md file is stored."""
    dev, devin, rail, freight, old, new = _seed(emb)
    j = api.get(f"/api/nodes/{dev.id}/page").json()
    assert j["name"] == "Dev" and j["type"] == "person"
    assert j["markdown"].startswith("# Dev (person)") and "works_at → Rail Company" in j["markdown"]
    assert not list(kp.entities.glob("*/**/*.md"))
    assert api.get("/api/nodes/01a14648-da2e-7255-9722-de4f676ef53f/page").status_code == 404


def test_list_messages_groups_by_channel_then_month(api, emb):
    """Home+ browsing: counts per channel, per month inside a channel, then one month's messages, newest first."""
    items = [{"channel": "slack", "text": f"standup note {m}.{i}", "received_at": f"2026-0{m}-1{i}T10:00:00Z",
              "external_id": f"s{m}{i}"} for m in (3, 4) for i in range(3)]
    items.append({"channel": "email", "text": "hello from email", "received_at": "2026-04-02T10:00:00Z",
                  "external_id": "e1"})
    assert api.post("/api/ingest/batch", json={"items": items}).status_code == 200
    r = api.get("/api/messages").json()
    assert r["channels"] == {"slack": 6, "email": 1} and r["messages"] == []
    assert r["stages"] == {"waiting": 7, "processed": 0, "noise": 0}         # new messages wait to be processed
    assert api.get("/api/messages", params={"stage": "processed"}).json()["channels"] == {}
    assert api.get("/api/messages", params={"stage": "waiting"}).json()["channels"] == {"slack": 6, "email": 1}
    r = api.get("/api/messages", params={"channel": "slack"}).json()
    assert r["months"] == {"2026-04": 3, "2026-03": 3}
    r = api.get("/api/messages", params={"channel": "slack", "month": "2026-03", "limit": 2}).json()
    assert r["total"] == 3 and r["next_offset"] == 2
    assert [m["snippet"] for m in r["messages"]] == ["standup note 3.2", "standup note 3.1"]
    r = api.get("/api/messages", params={"channel": "slack", "month": "2026-03", "offset": 2}).json()
    assert [m["snippet"] for m in r["messages"]] == ["standup note 3.0"] and r["next_offset"] is None


def test_noise_is_listed_and_the_owner_can_say_it_is_not_noise(api, emb):
    """Content's noise branch (months from the archive folders), and "not noise": back to sorted, in search, and a
    fact-finding task waiting for the AI app."""
    r = api.post("/api/ingest/batch", json={"items": [{"channel": "slack", "text": "Rail Company renewal is due in Nov.",
                                                         "received_at": "2026-03-05T10:00:00Z", "external_id": "n1"}]})
    sid = r.json()["items"][0]["source_id"]
    t = api.post("/api/tasks/next", json={"kinds": ["triage"], "limit": 1}).json()["tasks"][0]
    api.post(f"/api/tasks/{t['id']}/submit", json={"result": {"items": [{
        "source_id": sid, "relevant": False, "kind": "noise", "domain": "work", "mentions": [], "priority": "low",
        "reason": "chatter"}]}})
    r = api.get("/api/messages").json()
    assert r["stages"] == {"waiting": 0, "processed": 0, "noise": 1}
    r = api.get("/api/messages", params={"stage": "noise"}).json()
    assert r["months"] == {"2026-03": 1}
    r = api.get("/api/messages", params={"stage": "noise", "month": "2026-03"}).json()
    assert [m["id"] for m in r["messages"]] == [sid] and "renewal" in r["messages"][0]["snippet"]

    out = api.post(f"/api/messages/{sid}/not_noise", json={"reason": "it has a date"}).json()
    assert out["tier"] == "staged" and len(out["tasks"]) == 1
    src = api.get(f"/api/messages/{sid}").json()
    assert src["noise"] is False and src["tier"] == "staged" and src["classification"]["executor"] == "owner"
    assert api.get("/api/messages").json()["stages"] == {"waiting": 1, "processed": 0, "noise": 0}
    assert api.get("/api/messages/search", params={"query": "renewal"}).json()["results"][0]["source_id"] == sid
    assert api.get("/api/tasks/summary").json()["open"]["extract"]["waiting"] == 1
    again = api.post(f"/api/messages/{sid}/not_noise", json={})
    assert again.status_code == 409


def test_list_messages_groups_slack_by_channel(api, emb, user):
    """Slack in Home+: channel names (from each thread's heading), then that channel's threads, newest first."""
    from kb.connectors.slack import SlackMessage, SlackThread
    from kb.services import connectors
    for ch, name, ts in (("C42", "pricing", "1792092619.965289"), ("C42", "pricing", "1792192619.965289"),
                         ("C7", "standup", "1792092700.000100")):
        connectors.ingest_slack(user, ch, name, [SlackThread(thread_ts=ts, messages=[
            SlackMessage(ts=ts, user_name="Ana Ruiz", text=f"note in {name} at {ts}")])], "acme.slack.com")
    r = api.get("/api/messages", params={"channel": "slack"}).json()
    assert r["places"] == {"#pricing": 2, "#standup": 1}
    r = api.get("/api/messages", params={"channel": "slack", "place": "#pricing"}).json()
    assert r["total"] == 2 and [m["place"] for m in r["messages"]] == ["#pricing", "#pricing"]
    assert r["messages"][0]["received_at"] > r["messages"][1]["received_at"]      # newest first
    assert "note in pricing" in r["messages"][0]["snippet"]


def test_node_view_has_a_card_for_each_linked_entry(api, emb):
    """Home+ entry cards: every linked entry with its type, summary and key details, in one request."""
    dev, devin, rail, freight, old, new = _seed(emb)
    v = api.get(f"/api/nodes/{dev.id}/view").json()
    assert v["entity"]["name"] == "Dev" and {l["id"] for l in v["entity"]["links"]} == {old.id, new.id}
    assert set(v["neighbours"]) == {rail.id, freight.id}
    assert v["neighbours"][rail.id]["name"] == "Rail Company" and v["neighbours"][rail.id]["type"] == "organization"
    assert v["messages"] == [] and v["asked"] == [] and v["attention"] == []
    assert api.get("/api/nodes/01a14648-da2e-7255-9722-de4f676ef53f/view").status_code == 404
