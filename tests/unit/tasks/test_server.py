"""Phase 12 (plan A.12, D-042): the server executor does the AI tasks configured for it — at once or after the
client had its chance — within a daily budget, repairs a rejected result once, and gives back what it cannot do."""
from datetime import timedelta

import pytest

from kb import config, timeutil
from kb.tasks import providers, queue, server


@pytest.fixture
def fake(monkeypatch):
    real = config.get
    settings = {("llm_tasks", "server_provider"): "fake",
                ("llm_tasks", "executors"): {"test.echo": ["server"], "triage": ["client", "server"]},
                ("llm_tasks", "daily_budget_usd"): 1.0}

    def get(*keys, default=None, **kw):
        return settings[keys] if keys in settings else real(*keys, default=default, **kw)
    monkeypatch.setattr(config, "get", get)
    providers.FakeProvider.calls = []
    providers.FakeProvider.answer = lambda instr, inp, schema: {"reversed": inp["text"][::-1]}
    yield settings
    providers.FakeProvider.answer = None


def test_does_tasks_for_the_server(user, fake):
    t = queue.create(user, "test.echo", {"text": "abc"})
    out = server.work(user)
    assert out.done == 1 and out.spent_usd > 0
    done = queue.get(user, t.id)
    assert done.status == "done" and done.result == {"reversed": "cba"} and done.executor == "server"
    assert done.usage == {"input": 1000, "output": 200}
    assert providers.FakeProvider.calls[0]["input"] == {"text": "abc"}
    assert server.spent(user) == pytest.approx(out.spent_usd)


def test_client_first_kinds_wait(user, fake):
    t = queue.create(user, "triage", {"items": []})
    assert server.work(user).done == 0 and queue.get(user, t.id).status == "waiting"
    later = timeutil.now_utc() + timedelta(minutes=31)
    assert [x.id for x in server._eligible(user, later)] == [t.id]
    q = queue.create(user, "extract", {})                             # client only: never
    assert q.id not in [x.id for x in server._eligible(user, later)]


def test_budget_stops_it(user, fake):
    fake[("llm_tasks", "daily_budget_usd")] = 0.000001
    a = queue.create(user, "test.echo", {"text": "a"})
    b = queue.create(user, "test.echo", {"text": "b"})
    out = server.work(user)
    assert out.done == 1 and out.stopped == "budget"
    assert queue.get(user, b.id).status == "waiting"                  # left for the client
    assert queue.get(user, a.id).status == "done"


def test_a_rejected_result_is_repaired_once(user, fake):
    answers = iter([{"reversed": "wrong"}, {"reversed": "olleh"}])
    providers.FakeProvider.answer = lambda instr, inp, schema: next(answers)
    t = queue.create(user, "test.echo", {"text": "hello"})
    out = server.work(user)
    assert out.done == 1 and out.repaired == 1
    assert "previous result was rejected" in providers.FakeProvider.calls[1]["instructions"]
    assert queue.get(user, t.id).result == {"reversed": "olleh"}


def test_gives_back_what_it_cannot_do(user, fake):
    providers.FakeProvider.answer = lambda instr, inp, schema: {"reversed": "still wrong"}
    t = queue.create(user, "test.echo", {"text": "hello"})
    out = server.work(user)
    assert out.done == 0 and out.given_back
    back = queue.get(user, t.id)
    assert back.status == "waiting" and back.error.startswith("server:")
    assert server.work(user).given_back == []                         # not taken again; the client may do it
    assert queue.claim(user, kinds=["test.echo"])[0].id == t.id


def test_rate_limited_stops_the_round(user, fake):
    providers.FakeProvider.answer = lambda instr, inp, schema: providers.RateLimited("slow down", 20)
    a = queue.create(user, "test.echo", {"text": "a"})
    queue.create(user, "test.echo", {"text": "b"})
    out = server.work(user)
    assert out.stopped == "rate limited" and len(providers.FakeProvider.calls) == 1
    back = queue.get(user, a.id)
    assert back.status == "waiting" and not (back.error or "").startswith("server:")   # tried again later


def test_no_provider_does_nothing(user, fake):
    fake[("llm_tasks", "server_provider")] = None
    queue.create(user, "test.echo", {"text": "a"})
    assert server.work(user).stopped == "no provider"


def test_models_and_prices():
    assert server.model_for("triage", "anthropic") == ("claude-haiku-5-5", "low")
    assert server.model_for("extract", "anthropic") == ("claude-opus-5-5", "medium")
    assert server.cost("claude-opus-5-5", {"input": 1_000_000, "output": 100_000}) == pytest.approx(6.0)


def test_strict_schema():
    s = {"type": "object", "required": ["a"], "properties": {
        "a": {"type": "array", "minItems": 1, "items": {"type": "object", "properties": {"x": {"type": "string",
                                                                                              "maxLength": 9}}}}}}
    out = providers.strict_schema(s)
    assert out["additionalProperties"] is False and "minItems" not in out["properties"]["a"]
    assert out["properties"]["a"]["items"]["additionalProperties"] is False
    assert providers.strict_schema({"type": "object", "properties": {"d": {"type": "object"}}}) is None
    assert s["properties"]["a"]["minItems"] == 1                       # the original is untouched


class _Resp:
    def __init__(self, text, stop="end_turn"):
        self.stop_reason, self.stop_details, self.model = stop, None, "claude-opus-5-5"
        self.content = [type("B", (), {"type": "text", "text": text})()]
        self.usage = type("U", (), {"input_tokens": 50, "output_tokens": 7, "cache_read_input_tokens": 10,
                                    "cache_creation_input_tokens": 0})()


class _Client:
    def __init__(self, resp):
        self.sent = []
        outer = self

        class _M:
            def create(self, **kw):
                outer.sent.append(kw)
                return resp
        self.messages = _M()
        self.beta = type("Beta", (), {"messages": _M()})()


def test_anthropic_request_shape():
    c = _Client(_Resp('{"reversed": "cba"}'))
    p = providers.AnthropicProvider(client=c)
    r = p.run("claude-opus-5-5", "Reverse the text.", {"text": "abc"},
              {"type": "object", "required": ["reversed"], "properties": {"reversed": {"type": "string"}}}, "medium")
    assert r.data == {"reversed": "cba"} and r.usage == {"input": 60, "output": 7}
    sent = c.sent[0]
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default"
    assert sent["betas"] == ["server-side-fallback-2026-07-01"]
    assert sent["output_config"]["format"]["type"] == "json_schema" and sent["output_config"]["effort"] == "medium"
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert "thinking" not in sent and "temperature" not in sent
    with pytest.raises(providers.ProviderError):
        providers.AnthropicProvider(client=_Client(_Resp("", stop="refusal"))).run(
            "claude-haiku-5-5", "x", {}, {"type": "object", "properties": {}}, "low")
