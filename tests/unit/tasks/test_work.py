"""D-048: the worker loop in code with any AI — Claude Code (`claude -p`, here a stand-in script), an
OpenAI-compatible server (OpenAI, Groq, a local model) — run now and until the list is empty, within a daily
number of calls; Claude Code and a local model cost no dollars."""
import json
import stat
import sys

import pytest
from typer.testing import CliRunner

from kb import config
from kb.cli.main import app
from kb.tasks import providers, queue, server

STAND_IN = r'''#!{python}
import json, re, sys
args = sys.argv[1:]
stdin = sys.stdin.read()
open({log!r}, "a").write(json.dumps({{"args": args, "stdin": stdin}}) + "\n")
mode = open({mode!r}).read().strip()
if mode == "limit":
    print(json.dumps({{"type": "result", "subtype": "success", "is_error": True,
                      "result": "Claude usage limit reached. Your limit will reset at 5pm"}}))
    sys.exit(1)
data = json.loads(re.search(r"```json\n(.*)\n```", stdin, re.S).group(1))
print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "",
                  "structured_output": {{"reversed": data["text"][::-1]}},
                  "usage": {{"input_tokens": 3, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 0,
                            "output_tokens": 20}},
                  "modelUsage": {{"claude-haiku-5-5": {{}}}}}}))
'''


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """A stand-in for the `claude` command: answers test.echo tasks, logs each call."""
    log, mode = tmp_path / "calls.jsonl", tmp_path / "mode"
    mode.write_text("ok")
    script = tmp_path / "claude"
    script.write_text(STAND_IN.format(python=sys.executable, log=str(log), mode=str(mode)))
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    real = config.get
    settings = {("llm_tasks", "claude_code", "command"): str(script), ("llm_tasks", "server_provider"): None,
                ("llm_tasks", "daily_calls"): 500}

    def get(*keys, default=None, **kw):
        return settings[keys] if keys in settings else real(*keys, default=default, **kw)
    monkeypatch.setattr(config, "get", get)
    providers._PROVIDERS.pop("claude-code", None)
    calls = lambda: [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    yield {"settings": settings, "calls": calls, "mode": mode}


def test_claude_code_does_one_task_with_no_tools_and_the_schema(user, claude):
    t = queue.create(user, "test.echo", {"text": "abc"})
    out = server.work(user, provider="claude-code", force=True)
    assert out.done == 1 and out.calls == 1 and out.spent_usd == 0                 # the owner's plan: no dollars
    done = queue.get(user, t.id)
    assert done.result == {"reversed": "cba"} and done.model == "claude-haiku-5-5" and done.executor == "server"
    assert done.usage == {"input": 103, "output": 20}
    args = claude["calls"]()[0]["args"]
    assert args[:2] == ["-p", "--model"] and args[2] == "opus"                      # test.echo is a large kind
    assert args[args.index("--tools") + 1] == "" and "--strict-mcp-config" in args
    assert json.loads(args[args.index("--json-schema") + 1]) == t.output_schema
    assert args[args.index("--system-prompt") + 1] == t.instructions
    assert server.calls_today(user) == 1


def test_executors_setting_is_kept_unless_asked_now(user, claude):
    t = queue.create(user, "test.echo", {"text": "abc"})                            # client only by default
    assert server.work(user, provider="claude-code").done == 0
    assert queue.get(user, t.id).status == "waiting"
    assert server.work(user, provider="claude-code", force=True, kinds=["triage"]).done == 0
    assert server.work(user, provider="claude-code", force=True, kinds=["test.echo"]).done == 1


def test_until_empty_and_the_daily_calls(user, claude):
    for x in "abcde":
        queue.create(user, "test.echo", {"text": x})
    out = server.work_until_empty(user, "claude-code", limit=2)                    # three rounds of two
    assert out.done == 5 and out.calls == 5 and out.stopped is None
    claude["settings"][("llm_tasks", "daily_calls")] = 6
    for x in "fgh":
        queue.create(user, "test.echo", {"text": x})
    out = server.work_until_empty(user, "claude-code")
    assert out.done == 1 and out.stopped == "call cap"                              # 5 + 1 = the day's 6


def test_a_used_up_plan_stops_the_run_and_gives_the_task_back(user, claude):
    claude["mode"].write_text("limit")
    t = queue.create(user, "test.echo", {"text": "abc"})
    out = server.work(user, provider="claude-code", force=True)
    assert out.stopped == "rate limited" and "usage limit" in out.given_back[0]
    assert queue.get(user, t.id).status == "waiting"


def test_the_command(user, claude, emb):
    for x in "ab":
        queue.create(user, "test.echo", {"text": x})
    r = CliRunner().invoke(app, ["tasks", "work", user, "--provider", "claude-code", "--now", "--until-empty",
                                 "--embedder", "fake"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["done"] == 2


def test_openai_compatible_servers(monkeypatch):
    sent = {}

    class Reply:
        status_code, headers, text = 200, {}, ""

        def json(self):
            return {"model": "llama3", "choices": [{"message": {"content": '{"reversed": "cba"}'}}],
                    "usage": {"prompt_tokens": 7, "completion_tokens": 3}}
    import httpx
    monkeypatch.setattr(httpx, "post", lambda url, **kw: sent.update(url=url, **kw) or Reply())
    real = config.get
    base = {}
    monkeypatch.setattr(config, "get", lambda *k, default=None, **kw: base.get(k, real(*k, default=default, **kw)))
    local = providers.OpenAICompatibleProvider("local")
    with pytest.raises(providers.ProviderError, match="base_url is not set"):
        local.run("llama3", "do it", {"text": "abc"}, {"type": "object"}, "low")
    base[("llm_tasks", "local", "base_url")] = "http://127.0.0.1:11434/v1/"
    r = local.run("llama3", "do it", {"text": "abc"}, {"type": "object"}, "low")
    assert r.data == {"reversed": "cba"} and sent["url"] == "http://127.0.0.1:11434/v1/chat/completions"
    assert "Authorization" not in sent["headers"]                                 # a local server: no key
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(providers.ProviderError, match="OPENAI_API_KEY"):
        providers.get("openai").run("m", "x", {}, {"type": "object"}, "low")
    with pytest.raises(providers.ProviderError, match="unknown provider"):
        providers.get("chatgpt-app")


def test_consistency_compares_runs_in_scratch_memories(user, emb, monkeypatch, tmp_path):
    """Two runs of a fake AI that changes its mind about one message: the report says which, and how much the
    runs agree; the scratch memories are gone afterwards and the source memory is untouched."""
    from kb.ingest.raw import RawItem
    from kb.services import context
    from kb.services.ingest import ingest
    from kb.tasks import consistency
    from kb.jobs.scheduler import users
    context.set_embedder(emb)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    ingest(user, [RawItem(channel="slack", text="Priya now owns the revenue report."),
                  RawItem(channel="slack", text="thanks!"), RawItem(text="Dentist on Friday at 3.")])
    seen = {"n": 0}

    def answer(instr, inp, schema):
        if "items" not in inp:                                    # finding facts: not this fake's job
            return providers.ProviderError("sorting only")
        seen["n"] += 1
        return {"items": [{"source_id": it["source"]["id"], "relevant": it["source"]["text"] != "thanks!"
                           or seen["n"] > 1, "kind": "fact", "domain": "personal", "mentions": [],
                           "priority": "normal", "reason": "test"} for it in inp["items"]]}
    providers.FakeProvider.answer = answer
    try:
        r = consistency.run("fake", messages=3, runs=2, source_user=user)
    finally:
        providers.FakeProvider.answer = None
    assert r.messages == 3 and len(r.runs) == 2
    assert r.keep_or_noise_same_every_run == round(2 / 3, 3)
    assert [d["text"] for d in r.differing_messages] == ["thanks!"]
    assert r.differing_messages[0]["decided"] == ["noise", "keep:fact"]
    assert users() == [user] and (tmp_path / "quality" / "consistency").exists()
