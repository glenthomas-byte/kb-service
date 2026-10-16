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
    sidecar = nodes.render_sidecar(e, {l.to_id: nodes.load_node(kp, l.to_id).name for l in e.links})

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
