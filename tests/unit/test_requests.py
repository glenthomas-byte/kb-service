"""The web start page (D-047): pick a user on this computer; every question asked, newest first, with how it was
searched — the context decision, the entities matched, the facts, the word and meaning hits."""
from fastapi.testclient import TestClient

from kb.api import ratelimit, tokens
from kb.ingest.raw import RawItem
from kb.services.ingest import ingest
from kb.store.commit import commit
from kb.store.users import init_user
from tests.conftest import cs, ent, link

PLAN = {"question": "Where does Dev work?", "mentions": [{"text": "Dev", "type": "person", "role": "subject"}],
        "ask": {"what": "employer", "relation": "works_at"}, "answer_shape": "value"}


def _seed(user, emb):
    dev, rail = ent("person", "Dev Patel", aliases=["Dev"]), ent("organization", "Rail Co")
    commit(cs(user=user, entities_upsert=[dev, rail], links_upsert=[link(dev, "works_at", rail)]), embedder=emb)
    ingest(user, [RawItem(text="Dev started at Rail Co on Monday.")])
    return dev


def test_the_page_picks_a_user_on_this_computer(api, user, emb):
    init_user("u2", embedder=emb)
    out = api.get("/api/users").json()
    assert out == {"users": ["u1", "u2"], "current": "u1", "can_switch": True}
    assert api.get("/api/overview", headers={"X-KB-User": "u2"}).json()["user"] == "u2"
    assert api.get("/api/overview").json()["user"] == "u1"
    r = api.get("/api/overview", headers={"X-KB-User": "nobody"})
    assert r.status_code == 404 and "nobody" in r.json()["error"]["message"]
    with api.websocket_connect("/ws?user=u2") as ws:
        assert ws.receive_json()["user"] == "u2"


def test_with_tokens_the_token_decides(api, user, emb, monkeypatch, tmp_path):
    monkeypatch.setenv("KB_AUTH_MODE", "token")
    monkeypatch.setenv("KB_TOKENS_FILE", str(tmp_path / "tokens.json"))
    ratelimit.reset()
    init_user("u2", embedder=emb)
    from kb.api.app import create_app
    c, t = TestClient(create_app()), tokens.create("u1", "test")
    h = {"Authorization": f"Bearer {t}", "X-KB-User": "u2"}
    assert c.get("/api/overview", headers=h).json()["user"] == "u1"
    assert c.get("/api/users", headers=h).json() == {"users": ["u1"], "current": "u1", "can_switch": False}
    ratelimit.reset()


def test_requests_newest_first_with_how_each_was_searched(api, user, emb):
    _seed(user, emb)
    first = api.post("/api/retrieve", json={"plan": {**PLAN, "question": "Who is Dev?"}}).json()
    second = api.post("/api/retrieve", json={"plan": PLAN}).json()
    fact = second["facts"][0]["id"]
    api.post("/api/answers", json={"material_id": second["material_id"], "answer": "Rail Co.", "cited": [fact],
                                   "confidence": 0.9})
    rows = api.get("/api/requests").json()
    assert [r["material_id"] for r in rows["requests"]] == [second["material_id"], first["material_id"]]
    top = rows["requests"][0]
    assert top["answer"]["first_line"] == "Rail Co." and not top["answer"]["weak"] and top["facts"] == 1
    assert top["searched"] == "every context" and rows["requests"][1]["answer"] is None

    one = api.get(f"/api/requests/{second['material_id']}").json()
    assert one["material"]["question"] == "Where does Dev work?" and one["answer"]["cited"] == [fact]
    steps = {s["component"]: s for s in one["trace"]["step_list"]}
    ctx_steps = [s for s in one["trace"]["step_list"] if s["component"] == "context"]
    assert ctx_steps[0]["output"]["searched_in"] == "every context"
    assert ctx_steps[-1]["output"]["memory_out"]["came_from"] == "personal"     # this answer: from personal
    meant = next(s for s in one["trace"]["step_list"] if s["action"] == "who or what the question means")
    found = meant["output"][0]["found"]
    assert found[0]["name"] == "Dev Patel" and found[0]["clear"] and "score" in found[0]
    assert steps["graph"]["details"]["facts"][0]["id"] == fact
    msg = steps["message_vectors"]["details"]
    assert msg["searches"][0]["words"]["top"] and msg["searches"][0]["meaning"]["top"]
    assert "similarity" in msg["searches"][0]["meaning"]["top"][0] and msg["reranked"]["pool"] >= 1
    assert api.get("/api/requests/nope").status_code == 404


def test_a_second_pass_is_shown_under_the_first(user, emb):
    from kb.retrieve import ask as ask_mod
    from kb.services import context
    from kb.services.requests import get_request, list_requests
    context.set_embedder(emb)
    _seed(user, emb)
    out = ask_mod.ask_structured(user, PLAN)
    m_id = out.tasks[0].parent_ref["material_id"]
    from kb.tasks import queue
    fact = out.tasks[0].input["material"]["facts"][0]["id"]
    queue.submit(user, out.tasks[0].id, {"answer": "Maybe Rail Co.", "cited": [fact], "confidence": 0.2,
                                          "needs_clarification": None})            # weak → a wider second pass
    rows = list_requests(user).requests
    assert len(rows) == 1 and rows[0].material_id == m_id and rows[0].second_pass
    assert get_request(user, rows[0].second_pass).first_pass == m_id
