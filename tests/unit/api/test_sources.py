"""Sources and /memsync (D-053): the owner's sources, a sync run's life, and stopping it."""
import anyio

from tests.unit.api.test_mcp import _session, server_url  # noqa: F401 (fixture)


def _add(api, **body):
    return api.post("/api/sources", json={"action": "add", **body})


def test_sources_are_added_changed_paused_and_removed(api):
    r = _add(api, type="slack", name="Work Slack", settings={"workspace": "acme.slack.com",
                                                             "channels": ["cdm_support", "#pricing"]})
    assert r.status_code == 200, r.text
    s = r.json()["sources"][0]
    assert s["settings"]["channels"] == ["#cdm_support", "#pricing"] and s["start"] == "all"      # everything by default
    assert s["server_access"]["status"] == "not_connected"
    r = api.post("/api/sources", json={"action": "update", "id": s["id"], "start": "2026-09-01",
                                       "settings": {"channels": ["#pricing"]}}).json()["sources"][0]
    assert r["start"] == "2026-09-01" and r["settings"] == {"workspace": "acme.slack.com", "channels": ["#pricing"]}
    assert api.post("/api/sources", json={"action": "pause", "id": s["id"]}).json()["sources"][0]["paused"] is True
    _add(api, type="general", name="Jira CDM", settings={"what": "issues and comments in Jira project CDM",
                                                         "label": "jira"})
    out = api.get("/api/sources").json()
    assert [x["name"] for x in out["sources"]] == ["Work Slack", "Jira CDM"] and "general" in out["types"]
    assert api.post("/api/sources", json={"action": "remove", "id": s["id"]}).json()["sources"][0]["name"] == "Jira CDM"


def test_sources_refuse_what_they_cannot_keep(api):
    assert _add(api, type="slack", name="x", settings={"password": "p"}).status_code == 422          # no such setting
    assert _add(api, type="gmail", name="x", start="last year").status_code == 422
    assert _add(api, type="general", name="x").status_code == 422                                    # needs `what`
    r = _add(api, type="gmail", name="x", server_access={"token": "secret"})
    assert r.status_code == 422 and "not stored yet" in r.json()["error"]["message"]
    assert api.get("/api/sources").json()["sources"] == []


def test_a_sync_run_starts_records_progress_and_finishes(api):
    s = _add(api, type="slack", name="Work Slack", settings={"workspace": "acme.slack.com", "channels": ["#a"]})
    sid = s.json()["sources"][0]["id"]
    _add(api, type="gmail", name="Paused mail", settings={"account": "me@acme.com"})
    paused = api.get("/api/sources").json()["sources"][1]["id"]
    api.post("/api/sources", json={"action": "pause", "id": paused})
    start = api.post("/api/sync", json={"action": "start", "by": "Claude Code"}).json()
    run = start["state"]["run_id"]
    assert start["running"] and [x["name"] for x in start["sources"]] == ["Work Slack"]              # paused left out
    assert api.post("/api/sync", json={"action": "start"}).status_code == 409                       # one at a time
    r = api.post("/api/store", json={"kind": "message", "sync_run": run, "items": [{"text": "hello from #a"}]})
    assert r.status_code == 200
    api.post("/api/sync", json={"action": "progress", "run_id": run, "source_id": sid,
                                "positions": {"#a": "1792092624.882739"}})
    assert api.get("/api/sources").json()["sources"][0]["positions"] == {"#a": "1792092624.882739"}
    fin = api.post("/api/sync", json={"action": "finish", "run_id": run, "summary": {"pulled": {"Work Slack": 1}}}).json()
    assert fin["running"] is False and fin["state"]["summary"]["pulled"] == {"Work Slack": 1}
    assert api.post("/api/store", json={"kind": "message", "sync_run": run,
                                        "items": [{"text": "late"}]}).status_code == 409             # run finished


def test_memstop_stops_the_run_but_not_other_work(api):
    run = api.post("/api/sync", json={"action": "start"}).json()["state"]["run_id"]
    stop = api.post("/api/sync", json={"action": "stop"}).json()
    assert stop["state"]["stop_requested"] is True
    status = api.post("/api/sync", json={"action": "status"}).json()
    assert status["running"] and "stop was requested" in status["note"]
    for path, body in (("/api/store", {"kind": "message", "items": [{"text": "more"}]}), ("/api/tasks/next", {})):
        r = api.post(path, json={**body, "sync_run": run})
        assert r.status_code == 409 and "stopped this sync" in r.json()["error"]["message"]
        assert api.post(path, json=body).status_code == 200                  # the owner's other work goes on
    api.post("/api/sync", json={"action": "finish", "run_id": run, "summary": {"stopped": True}})
    again = api.post("/api/sync", json={"action": "start"}).json()           # a new sync clears the stop
    assert again["running"] and again["state"]["stop_requested"] is False
    assert api.post("/api/sync", json={"action": "stop"}).json()["state"]["stop_requested"] is True


def test_stop_with_nothing_running(api):
    r = api.post("/api/sync", json={"action": "stop"}).json()
    assert r["running"] is False and r["note"] == "no sync is running"


def test_memsync_and_memstop_are_published_to_ai_apps(server_url):
    async def go(s):
        tools = {t.name for t in (await s.list_tools()).tools}
        sync = (await s.get_prompt("memsync")).messages[0].content.text
        stop = (await s.get_prompt("memstop")).messages[0].content.text
        return tools, sync, stop
    tools, sync, stop = anyio.run(_session, server_url, go)
    assert {"sources", "source_change", "sync", "store", "next_tasks"} <= tools
    assert "action `start`" in sync and "sync_run" in sync and "action `finish`" in sync and "stopped" in sync
    assert "action `stop`" in stop
