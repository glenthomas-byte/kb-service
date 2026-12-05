"""D-057 step 5: the Access page — connected apps (list, change contexts, disconnect), program keys with contexts
(create once-shown, list, revoke) and who may manage them (the person, never a key)."""
from tests.unit.api.test_google_signin import g  # noqa: F401 — the fixtures
from tests.unit.api.test_oauth import _bearer, app  # noqa: F401


def test_connected_apps_listed_changed_and_disconnected(app):
    k = app.keys()                                          # Personal ticked
    mine = app.client.get("/api/access/mine").json()
    assert [(a["name"], a["contexts"]) for a in mine["apps"]] == [("Claude Code", ["personal"])]
    assert [c["id"] for c in mine["contexts"]] == ["personal", "divorce"] and mine["can_manage_access"]
    gid = mine["apps"][0]["id"]
    h = _bearer(k["access_token"])
    cookie = dict(app.client.cookies)
    app.client.cookies.clear()
    assert [c["id"] for c in app.client.get("/api/contexts", headers=h).json()["contexts"]] == ["personal"]
    app.client.cookies.update(cookie)
    r = app.client.post("/api/access/apps/contexts", json={"id": gid, "contexts": ["personal", "divorce", "nope"]})
    assert r.json()["apps"][0]["contexts"] == ["personal", "divorce"]          # unknown ids dropped
    assert app.client.post("/api/access/apps/contexts", json={"id": gid, "contexts": []}).status_code == 422
    app.client.cookies.clear()
    assert {c["id"] for c in app.client.get("/api/contexts", headers=h).json()["contexts"]} == {"personal", "divorce"}
    app.client.cookies.update(cookie)
    assert app.client.post("/api/access/apps/revoke", json={"id": gid}).json()["apps"] == []
    app.client.cookies.clear()
    assert app.client.get("/api/contexts", headers=h).status_code == 401           # stopped at once


def test_program_keys_with_contexts(app, user):
    r = app.client.post("/api/access/keys/create", json={"name": "nightly worker", "contexts": ["personal"], "days": 30})
    assert r.status_code == 200, r.text
    key, row = r.json()["key"], r.json()["row"]
    assert key.startswith("kb_") and row["contexts"] == ["personal"] and row["name"] == "nightly worker"
    listed = app.client.get("/api/access/mine").json()["keys"]
    assert [x["prefix"] for x in listed] == [row["prefix"]] and key not in str(listed)       # shown once only
    cookie = dict(app.client.cookies)
    app.client.cookies.clear()
    h = _bearer(key)
    assert [c["id"] for c in app.client.get("/api/contexts", headers=h).json()["contexts"]] == ["personal"]
    assert app.client.get("/api/nodes", params={"context": "divorce"}, headers=h).status_code == 403
    assert app.client.post("/api/export", headers=h).status_code == 403              # limited: as an app's key
    assert app.client.get("/api/access/mine", headers=h).status_code == 403          # a key cannot manage keys
    app.client.cookies.update(cookie)
    assert app.client.post("/api/access/keys/revoke", json={"prefix": row["prefix"]}).json()["keys"] == []
    app.client.cookies.clear()
    assert app.client.get("/api/contexts", headers=h).status_code == 403             # revoked


def test_only_the_person_manages_access(app, user):
    from kb.api import accounts, tokens
    full = tokens.create(user, "script")                                            # a full program key
    k = app.keys(["personal", "divorce"])["access_token"]
    app.client.cookies.clear()
    for t in (full, k):
        assert app.client.get("/api/access/mine", headers=_bearer(t)).status_code == 403
        assert app.client.post("/api/access/invite", headers=_bearer(t),
                               json={"email": "x@example.com"}).status_code == 403
    accounts.invite(user, "friend@example.com")                                     # a member: own apps and keys,
    app.sign_in("friend@example.com")                                               # no invites
    mine = app.client.get("/api/access/mine").json()
    assert mine["apps"] == [] and not mine["can_manage_access"]
    assert app.client.post("/api/access/keys/revoke", json={"prefix": tokens.for_user(user)[0]["prefix"]}
                           ).status_code == 404                                     # someone else's key


def test_local_mode_page_works(api):
    mine = api.get("/api/access/mine").json()
    assert mine["auth"] == "local" and mine["can_manage_access"] and mine["apps"] == []
    r = api.post("/api/access/keys/create", json={"name": "s", "contexts": ["personal"], "days": 0})
    assert r.json()["row"]["expires_at"] is None
