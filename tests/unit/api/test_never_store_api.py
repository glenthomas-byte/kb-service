"""D-059 through the API: suggest_never_store is an AI tool; the rules and the decision on a suggestion are the
owner's, on the web — refused to an app's key and to MCP calls."""
from tests.unit.api.test_google_signin import g  # noqa: F401 — the fixtures
from tests.unit.api.test_oauth import _bearer, app  # noqa: F401


def test_an_app_suggests_and_the_owner_decides_on_the_web(app):
    k = app.keys(["personal", "divorce"])["access_token"]
    cookies = dict(app.client.cookies)
    app.client.cookies.clear()
    h = _bearer(k)
    r = app.client.post("/api/never-store/suggest", headers=h,
                        json={"name": "Court", "level": "divorce", "when": {"from": ["@court.test"]}})
    assert r.status_code == 200, r.text
    pid = r.json()["proposal_id"]
    assert app.client.post(f"/api/proposals/{pid}/confirm", headers=h).status_code == 403     # not by the app
    assert app.client.post(f"/api/never-store/suggestions/{pid}/accept", headers=h).status_code == 403
    assert app.client.get("/api/never-store", headers=h).status_code == 403
    assert app.client.post("/api/never-store", headers=h,
                           json={"name": "x", "level": "personal", "when": {"text": ["x"]}}).status_code == 403
    app.client.cookies.update(cookies)                                                         # the owner, signed in
    r = app.client.post(f"/api/never-store/suggestions/{pid}/accept", json={})
    assert r.status_code == 200, r.text
    assert [(x["name"], x["level"]) for x in r.json()["rules"]] == [("Court", "divorce")]


def test_mcp_calls_cannot_manage_rules(app):
    r = app.client.get("/api/never-store", headers={"X-KB-Channel": "mcp"})
    assert r.status_code == 403
    r = app.client.post("/api/never-store", json={"name": "HR", "when": {"text": ["disciplinary"]}})
    assert r.status_code == 422 and "level" in r.json()["error"]["message"]                    # never guessed
    r = app.client.post("/api/never-store", json={"name": "HR", "level": "personal",
                                                  "when": {"text": ["disciplinary"]}})
    assert r.status_code == 200 and r.json()["rules"][0]["level_label"] == "Personal"


def test_the_tool_is_offered_to_ai_apps(app):
    from kb.api.mcp_bridge import HIDDEN_FROM_AI, build_tools
    from kb.api.app import create_app
    tools = build_tools(create_app())
    assert "suggest_never_store" in tools and "suggest_never_store" not in HIDDEN_FROM_AI
    assert not any("never-store" in t["path"] and n != "suggest_never_store" for n, t in tools.items())
