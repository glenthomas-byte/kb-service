"""Step 5: the AI task round trip over REST and MCP (plan 2.11 E2E item 5)."""
import anyio

from tests.unit.api.test_mcp import _session, server_url  # noqa: F401  (fixture)


def test_rest_round_trip(api):
    t = api.post("/api/tasks/test", json={"text": "hello"}).json()["tasks"][0]
    assert t["status"] == "claimed" and t["output_schema"]["required"] == ["reversed"]
    bad = api.post(f"/api/tasks/{t['id']}/submit", json={"result": {"reversed": "hello"}})
    assert bad.status_code == 422 and "should be 'olleh'" in bad.json()["error"]["message"]
    ok = api.post(f"/api/tasks/{t['id']}/submit", json={"result": {"reversed": "olleh"}, "model": "claude-test"})
    assert ok.status_code == 200 and ok.json()["status"] == "done"
    assert api.get(f"/api/tasks/{t['id']}").json()["model"] == "claude-test"


def test_queue_flow_rest(api):
    """Inline tasks released back to the queue are picked up again with next_tasks."""
    ids = [api.post("/api/tasks/test", json={"text": f"t{i}"}).json()["tasks"][0]["id"] for i in range(3)]
    for i in ids:
        assert api.post(f"/api/tasks/{i}/release").json()["status"] == "waiting"
    assert api.get("/api/tasks/summary").json()["open"] == {"test.echo": {"waiting": 3}}
    got = api.post("/api/tasks/next", json={"limit": 2}).json()
    assert [t["id"] for t in got["tasks"]] == ids[:2] and got["still_waiting"] == {"test.echo": 1}
    assert api.post("/api/tasks/next", json={"kinds": ["extract"]}).json()["tasks"] == []


def test_mcp_round_trip(server_url):  # noqa: F811
    async def go(s):
        created = await s.call_tool("create_test_task", {"text": "abc"})
        task = created.structured_content["tasks"][0]
        wrong = await s.call_tool("submit_task", {"task_id": task["id"], "result": {"reversed": "abc"}})
        right = await s.call_tool("submit_task", {"task_id": task["id"], "result": {"reversed": "cba"},
                                                  "model": "claude"})
        released = await s.call_tool("create_test_task", {"text": "x"})
        rid = released.structured_content["tasks"][0]["id"]
        await s.call_tool("release_task", {"task_id": rid})
        nxt = await s.call_tool("next_tasks", {"limit": 5})
        summary = await s.call_tool("task_summary", {})
        tools = {t.name: t for t in (await s.list_tools()).tools}
        return task, wrong, right, nxt, summary, tools, rid
    task, wrong, right, nxt, summary, tools, rid = anyio.run(_session, server_url, go)
    assert "Reverse" in task["instructions"]
    assert wrong.is_error and wrong.content[0].text.startswith("validation: result rejected")
    assert not right.is_error and right.structured_content["status"] == "done"
    assert [t["id"] for t in nxt.structured_content["tasks"]] == [rid] and "submit_task" in nxt.structured_content["how_to"]
    assert summary.structured_content["open"]["test.echo"]["claimed"] == 1
    assert tools["get_task"].annotations.read_only_hint is True and tools["submit_task"].annotations.read_only_hint is False
    assert tools["next_tasks"].input_schema["properties"]["limit"]["maximum"] == 50
