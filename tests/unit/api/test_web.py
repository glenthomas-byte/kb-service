"""Phase 11 step 1: the read tools for the web app (plan 11.3) and the app served at / (D-037 item 3)."""
from datetime import timedelta

from kb import config
from kb.schema.models import Answer, Status
from kb.store import files
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent, link


def _world(user, emb):
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"], updated_at=NOW - timedelta(days=2)),
         "theo": ent("person", "Theo Brooks", updated_at=NOW),
         "acme": ent("organization", "Acme", updated_at=NOW - timedelta(days=1))}
    ls = [link(e["dev"], "works_at", e["acme"]), link(e["theo"], "works_at", e["acme"], status=Status.proposed)]
    commit(cs(user, entities_upsert=list(e.values()), links_upsert=ls), embedder=emb)
    d = KnowledgePaths.for_user(user).record_dir("answers")
    d.mkdir(parents=True, exist_ok=True)
    for i, (q, text) in enumerate([("Where does Dev work?", "Acme.\nDev Patel works at Acme."),
                                   ("Who is Theo?", "Theo Brooks, who may work at Acme (unconfirmed).")]):
        a = Answer(id=f"01a14c00-0000-7000-8000-00000000000{i}", question=q, text=text, cited=["x", "y"][:i + 1],
                   confidence=0.9, created_at=NOW + timedelta(minutes=i))
        files.write_json(d / f"{a.id}.json", a)
    return e


def test_list_nodes_by_type_name_and_recent_first(api, user, emb):
    e = _world(user, emb)
    out = api.get("/api/nodes").json()
    assert [n["name"] for n in out["nodes"]] == ["Theo Brooks", "Acme", "Dev Patel"]     # recently changed first
    assert out["by_type"] == {"organization": 1, "person": 2} and out["total"] == 3
    people = api.get("/api/nodes", params={"type": "person", "sort": "name"}).json()
    assert [n["name"] for n in people["nodes"]] == ["Dev Patel", "Theo Brooks"]
    theo = next(n for n in people["nodes"] if n["id"] == e["theo"].id)
    assert theo["facts"] == 1 and theo["claims"] == 1                                   # a claim counts as both
    assert [n["name"] for n in api.get("/api/nodes", params={"q": "dev"}).json()["nodes"]] == ["Dev Patel"]
    page = api.get("/api/nodes", params={"limit": 2}).json()
    rest = api.get("/api/nodes", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    assert len(page["nodes"]) == 2 and [n["name"] for n in rest["nodes"]] == ["Dev Patel"] and not rest["next_cursor"]


def test_list_answers_newest_first(api, user, emb):
    _world(user, emb)
    out = api.get("/api/answers").json()
    assert [a["question"] for a in out["answers"]] == ["Who is Theo?", "Where does Dev work?"]
    assert out["answers"][1]["first_line"] == "Acme." and out["answers"][0]["cited"] == 2
    assert [a["question"] for a in api.get("/api/answers", params={"q": "dev patel"}).json()["answers"]] == \
        ["Where does Dev work?"]


def test_overview(api, user, emb):
    _world(user, emb)
    o = api.get("/api/overview").json()
    assert o["user"] == user and o["entries"] == {"organization": 1, "person": 2} and o["facts"] == 2
    assert o["waiting"]["total"] == 0 and o["unconfirmed_claims"] == 0                 # nothing proposed by a message
    assert "backup" in o["jobs"] and o["backups"]["count"] == 0 and o["schema_version"]
    assert "file" in o["connectors"]["available"] and o["connectors"]["configured"] == {}


def test_the_web_app_is_served_at_the_root(user, emb, monkeypatch, tmp_path):
    (tmp_path / "index.html").write_text("<!doctype html><title>Memory</title>")
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: str(tmp_path) if k == ("web", "dist") else
                        user if k == ("auth", "local_user") else real_get(*k, **kw))
    from fastapi.testclient import TestClient
    from kb.api.app import create_app
    c = TestClient(create_app())
    page = c.get("/")
    assert page.status_code == 200 and "<title>Memory</title>" in page.text
    assert c.get("/health").json()["status"] == "ready"                                # routes still win
    assert c.get("/api/overview").status_code == 200
    assert c.get("/api/nope").status_code == 404


def test_an_entry_comes_with_the_names_its_facts_mention(api, user, emb):
    e = _world(user, emb)
    out = api.get(f"/api/nodes/{e['dev'].id}").json()
    assert out["names"] == {e["dev"].id: "Dev Patel", e["acme"].id: "Acme"}
