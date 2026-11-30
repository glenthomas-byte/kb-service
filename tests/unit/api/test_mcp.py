"""Step 3: MCP at /mcp generated from REST (plan 2.1), tested with the MCP SDK client."""
import json
import os
import socket
import sys
import threading
import time

import anyio
import pytest
import uvicorn

from kb.store.commit import commit
from tests.conftest import cs, ent, link


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server_url(api, emb):
    """The real app on a real port (api fixture already put it in local mode as u1 with the fake embedder)."""
    from kb.api.app import create_app
    port = _free_port()
    srv = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}/mcp"
    srv.should_exit = True
    t.join(5)


def _seed(emb):
    dev, devin, org = ent("person", "Dev"), ent("person", "Devin"), ent("organization", "Rail Company")
    commit(cs(entities_upsert=[dev, devin, org], links_upsert=[link(dev, "works_at", org)]), embedder=emb)
    return dev


async def _session(url, fn):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    async with streamable_http_client(url) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await fn(s)


def test_tools_listed_with_schemas_and_annotations(server_url):
    async def go(s):
        return (await s.list_tools()).tools
    tools = {t.name: t for t in anyio.run(_session, server_url, go)}
    assert {"find", "get_node", "schema_get"} <= set(tools)
    assert tools["find"].input_schema["required"] == ["name"]
    assert "type" in tools["find"].input_schema["properties"]
    assert tools["get_node"].input_schema["required"] == ["id"]
    assert tools["find"].annotations.read_only_hint is True
    assert "nickname" in tools["find"].description


def test_call_find_and_get_node(server_url, emb):
    dev = _seed(emb)

    async def go(s):
        f = await s.call_tool("find", {"name": "dev", "type": "person"})
        n = await s.call_tool("get_node", {"id": dev.id})
        return f, n
    f, n = anyio.run(_session, server_url, go)
    assert not f.is_error and [m["name"] for m in f.structured_content["matches"]] == ["Dev", "Devin"]
    assert json.loads(f.content[0].text)["matches"][0]["method"] == "exact"
    assert n.structured_content["entity"]["links"][0]["type"] == "works_at"


def test_errors_carry_code_and_hint(server_url):
    async def go(s):
        missing = await s.call_tool("get_node", {"id": "01a14648-da2e-7255-9722-de4f676ef53f"})
        bad_type = await s.call_tool("find", {"name": "x", "type": "spaceship"})
        unknown_arg = await s.call_tool("find", {"name": "x", "colour": "red"})
        return missing, bad_type, unknown_arg
    missing, bad_type, unknown_arg = anyio.run(_session, server_url, go)
    assert missing.is_error and missing.content[0].text.startswith("not_found:") and "find(name)" in missing.content[0].text
    assert bad_type.is_error and bad_type.content[0].text.startswith("validation:")
    assert unknown_arg.is_error and "no input 'colour'" in unknown_arg.content[0].text


def test_stdio_transport(user, emb, users_root):
    """`kb serve --stdio` as a separate process, the way a local MCP client launches it."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    _seed(emb)
    params = StdioServerParameters(command=sys.executable, args=["-m", "kb.cli.main", "serve", "--stdio", "--user", user,
                                                                 "--embedder", "fake"],
                                   env={**os.environ, "KB_USERS_ROOT": str(users_root)})

    async def go():
        async with stdio_client(params) as (r, w):
            async with ClientSession(r, w) as s:
                await s.initialize()
                names = [t.name for t in (await s.list_tools()).tools]
                res = await s.call_tool("find", {"name": "dev"})
                return names, res
    names, res = anyio.run(go)
    assert "find" in names and res.structured_content["matches"][0]["name"] == "Dev"


def test_the_service_publishes_a_prompt_to_work_through_waiting_tasks(server_url, user):
    """Any client can list and run `process_waiting_work`; it says what is waiting right now and how to do it with
    the MCP tools until none are left."""
    from kb.tasks import queue

    async def go(s):
        listed = (await s.list_prompts()).prompts
        empty = (await s.get_prompt("process_waiting_work")).messages[0].content.text
        for x in "ab":
            queue.create(user, "test.echo", {"text": x})
        busy = (await s.get_prompt("process_waiting_work")).messages[0].content.text
        return listed, empty, busy
    listed, empty, busy = anyio.run(_session, server_url, go)
    assert [p.name for p in listed] == ["memstop", "memsync", "process_waiting_work"]
    assert listed[2].title == "Process waiting work"
    assert "no tasks are waiting" in empty
    assert "Right now 2 tasks are waiting: 2 test.echo." in busy
    assert "next_tasks" in busy and "submit_task" in busy and "release_task" in busy and "{waiting}" not in busy


def test_every_reply_says_what_work_is_waiting(server_url, user, emb):
    """D-049 item 2: whatever a client calls, the reply notes the AI tasks waiting for this user, and the welcome
    note says to do them once the user's request is done. Tasks are not handed out with the note."""
    from kb.tasks import queue
    _seed(emb)

    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    async def session():
        async with streamable_http_client(server_url) as (r, w):
            async with ClientSession(r, w) as s:
                init = await s.initialize()
                quiet = await s.call_tool("find", {"name": "Dev"})
                for x in "abc":
                    queue.create(user, "test.echo", {"text": x})
                busy = await s.call_tool("find", {"name": "Dev"})
                taken = await s.call_tool("next_tasks", {"limit": 1})
                return init.instructions, quiet, busy, taken
    instructions, quiet, busy, taken = anyio.run(session)
    assert "keep going" in instructions and "process_waiting_work" in instructions
    assert "waiting_work" not in quiet.structured_content and len(quiet.content) == 1
    w = busy.structured_content["waiting_work"]
    assert w["waiting"] == 3 and w["by_kind"] == {"test.echo": 3}
    assert busy.content[-1].text.startswith("Waiting work: 3 AI tasks for this memory (3 test.echo).")
    assert busy.structured_content["matches"]                                   # the answer itself is unchanged
    assert "waiting_work" not in taken.structured_content                       # it says still_waiting itself
    assert queue.summary(user)["test.echo"] == {"waiting": 2, "claimed": 1}


# ---------------------------------------------------------------- D-050: consolidated tools for AI apps
def test_ai_apps_see_the_consolidated_tools(server_url):
    """ask_memory, store and correct replace 18 tools over MCP; the web and REST keep them all."""
    from kb.api.mcp_bridge import HIDDEN_FROM_AI

    async def go(s):
        return {t.name: t for t in (await s.list_tools()).tools}
    tools = anyio.run(_session, server_url, go)
    assert not HIDDEN_FROM_AI & set(tools)
    assert {"ask_memory", "store", "correct", "record_answer", "find", "get_node", "timeline", "next_tasks"} <= set(tools)
    assert tools["ask_memory"].input_schema["required"] == ["question"]
    assert "mentions" in tools["ask_memory"].input_schema["properties"]["plan"]["properties"]
    assert "works_at" in tools["ask_memory"].description
    assert tools["store"].input_schema["required"] == ["kind", "items"]
    assert "calendar_event: uid*" in tools["store"].description
    assert "end_fact(link_id, ended, node_id)" in tools["correct"].description


def test_ask_memory_sends_back_a_question_without_breakdown(server_url, emb, user):
    """Owner 2026-11-27, option A: words only are saved and sent back asking for the breakdown; the answered call
    replaces that first row, so Home shows the question once."""
    from kb.services.requests import list_requests
    _seed(emb)
    q = "Where does Dev work?"

    async def go(s):
        bare = await s.call_tool("ask_memory", {"question": q})
        rows_between = [r.question for r in list_requests(user).requests]
        full = await s.call_tool("ask_memory", {"question": q, "plan": {
            "mentions": [{"text": "Dev", "type": "person"}], "ask": {"what": "employer", "relation": "works_at"}}})
        return bare, rows_between, full
    bare, between, full = anyio.run(_session, server_url, go)
    assert bare.is_error and "plan" in bare.content[0].text and "mentions" in bare.content[0].text
    assert between == [q]                                        # saved on the first call
    assert not full.is_error and full.structured_content["question"] == q
    assert full.structured_content["things"] and full.structured_content["facts"]
    assert [r.question for r in list_requests(user).requests] == [q]  # still one row


def test_store_takes_every_kind(server_url, user):
    async def go(s):
        out = {}
        out["note"] = await s.call_tool("store", {"kind": "message", "items": [
            {"text": "Dev's daughter starts school in September.", "priority": "high"}]})
        out["whatsapp"] = await s.call_tool("store", {"kind": "message", "account": "+15550100", "items": [
            {"source": "whatsapp", "id": "w1", "from": "Ana", "text": "Book club moved to Thursday"}]})
        out["email"] = await s.call_tool("store", {"kind": "message", "account": "glen@home.com", "items": [
            {"source": "email", "id": "<m1@x>", "from": "dev@rail.co", "to": ["glen@home.com"], "subject": "Saturday",
             "when": "2026-11-20T09:15:00Z", "text": "Still on for the game?"}]})
        out["email_no_account"] = await s.call_tool("store", {"kind": "message", "items": [
            {"source": "email", "id": "<m2@x>", "from": "dev@rail.co", "when": "2026-11-20T09:15:00Z", "text": "hi"}]})
        out["calendar"] = await s.call_tool("store", {"kind": "calendar_event", "account": "primary", "items": [
            {"uid": "e1", "title": "Book club", "start": "2026-12-03T19:00:00Z", "end": "2026-12-03T21:00:00Z"}]})
        out["bad_calendar"] = await s.call_tool("store", {"kind": "calendar_event", "items": [{"uid": "e2"}]})
        out["contact"] = await s.call_tool("store", {"kind": "contact", "items": [
            {"name": "Ana Ruiz", "emails": ["ana@example.com"]}]})
        out["again"] = await s.call_tool("store", {"kind": "message", "account": "+15550100", "items": [
            {"source": "whatsapp", "id": "w1", "from": "Ana", "text": "Book club moved to Thursday"}]})
        return out
    o = anyio.run(_session, server_url, go)
    note = o["note"].structured_content
    assert note["stored"] == 1 and note["tasks"][0]["kind"] == "triage"        # a note just told: sorted now
    assert o["whatsapp"].structured_content["stored"] == 1
    assert o["again"].structured_content["duplicates"] == 1
    em = o["email"].structured_content
    assert em["stored"] == 1 and "email:glen@home.com" in em["cursors"]
    assert o["email_no_account"].is_error and "account" in o["email_no_account"].content[0].text
    assert o["calendar"].structured_content["events"] == 1
    assert o["bad_calendar"].is_error and "start" in o["bad_calendar"].content[0].text
    assert not o["contact"].is_error


def test_correct_sends_back_words_without_changes(server_url, emb):
    dev = _seed(emb)

    async def go(s):
        return await s.call_tool("correct", {"text": "Dev left Rail Company in June", "node_id": dev.id})
    r = anyio.run(_session, server_url, go)
    assert r.is_error and "changes" in r.content[0].text
