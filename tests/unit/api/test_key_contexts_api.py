"""D-057 step 4 through a real AI app key (kba_…): the app's ticked contexts hold on every request, tools that do not
follow contexts yet are refused to a limited app, and an app key works only with the AI tools."""
from tests.unit.api.test_google_signin import g  # noqa: F401 — the fixtures
from tests.unit.api.test_oauth import _bearer, app  # noqa: F401


def test_a_limited_app_sees_only_its_contexts(app):
    k = app.keys()["access_token"]                     # the default: Personal ticked, private Divorce not
    app.client.cookies.clear()
    h = _bearer(k)
    assert [x["id"] for x in app.client.get("/api/contexts", headers=h).json()["contexts"]] == ["personal"]
    r = app.client.get("/api/nodes", params={"context": "divorce"}, headers=h)
    assert r.status_code == 403 and "may not use the context" in r.json()["error"]["message"]
    assert app.client.get("/api/nodes", params={"context": "personal"}, headers=h).status_code == 200


def test_tools_that_do_not_follow_contexts_are_refused_to_a_limited_app(app):
    limited = app.keys()["access_token"]
    full = app.keys(["personal", "divorce"])["access_token"]       # every context ticked: no limit
    app.client.cookies.clear()
    r = app.client.post("/api/export", headers=_bearer(limited))
    assert r.status_code == 403 and "limited to some contexts" in r.json()["error"]["message"]
    assert app.client.post("/api/export", headers=_bearer(full)).status_code == 200
    assert app.client.get("/api/feed", headers=_bearer(full)).status_code == 200


def test_an_app_key_works_only_with_the_ai_tools(app):
    full = app.keys(["personal", "divorce"])["access_token"]
    app.client.cookies.clear()
    h = _bearer(full)
    assert app.client.get("/api/access/accounts", headers=h).status_code == 403     # managing access: the web only
    assert app.client.get("/api/messages", headers=h).status_code == 403            # web-only browsing
    assert app.client.get("/api/overview", headers=h).status_code == 200


def test_program_keys_and_the_web_have_no_limit(app, user):
    from kb.api import tokens
    t = tokens.create(user, "script")
    assert [x["id"] for x in app.client.get("/api/contexts").json()["contexts"]] == ["personal", "divorce"]  # web
    app.client.cookies.clear()
    r = app.client.get("/api/contexts", headers=_bearer(t))
    assert {x["id"] for x in r.json()["contexts"]} == {"personal", "divorce"}
    assert app.client.post("/api/export", headers=_bearer(t)).status_code == 200
