"""Phase 13 step 5 (plan 13.4, 13.3): /metrics parses as Prometheus text and moves when requests, tasks and jobs
happen; /api/admin is for operators only and shows no memory content."""
import re

import pytest

from kb import metrics
from kb.api import tokens
from kb.jobs import registry
from kb.store.commit import commit
from tests.conftest import cs, ent
from tests.unit.api.test_auth import _auth, token_mode  # noqa: F401 — the fixture

LINE = re.compile(r'^[a-zA-Z_:][a-zA-Z0-9_:]*(\{([a-zA-Z_][a-zA-Z0-9_]*="([^"\\]|\\.)*",?)*\})? -?[0-9.e+Inf-]+$')


def _parse(text: str) -> dict[str, float]:
    out = {}
    for ln in text.splitlines():
        if not ln or ln.startswith("# HELP ") or ln.startswith("# TYPE "):
            continue
        assert LINE.match(ln), ln
        k, v = ln.rsplit(" ", 1)
        out[k] = float(v)
    return out


@pytest.fixture(autouse=True)
def _fresh():
    metrics.reset()
    yield
    metrics.reset()


def test_metrics_move(api, user, emb):
    m0 = _parse(api.get("/metrics").text)
    api.get("/api/overview")
    api.get("/api/overview")
    commit(cs(user, entities_upsert=[ent("person", "Ana Kim")]), embedder=emb)
    registry.run(user, "backup")
    metrics._cache.clear()
    m = _parse(api.get("/metrics").text)
    assert m['kb_requests_total{tool="overview",channel="rest",status="200"}'] == 2
    assert m['kb_request_seconds_count{tool="overview"}'] == 2
    assert m['kb_commit_seconds_count{area="knowledge"}'] >= 1
    assert m['kb_job_runs_total{user="u1",job="backup"}'] >= 1
    assert m['kb_job_failed_in_a_row{user="u1",job="backup"}'] == 0
    assert m.get('kb_entries{user="u1",kind="person"}', 0) >= 1
    assert 0 <= m["kb_disk_used_fraction"] <= 1
    assert m != m0


def test_tasks_waiting_show(api, user):
    from kb.ingest.raw import RawItem
    from kb.jobs.sweep import sweep
    from kb.services.ingest import ingest
    ingest(user, [RawItem(text=f"note {i} about lunch with Ana") for i in range(3)])
    sweep(user)
    m = _parse(api.get("/metrics").text)
    assert any(k.startswith('kb_ai_tasks_waiting{user="u1"') and v > 0 for k, v in m.items())


def test_admin_is_for_operators_only(token_mode):  # noqa: F811
    client, t1, *_ = token_mode
    op = tokens.create("ops", "watching", role="operator")
    assert client.get("/api/admin/users", headers=_auth(t1)).status_code == 403          # a user's token
    assert client.get("/metrics", headers=_auth(t1)).status_code == 403
    assert client.get("/api/admin/users").status_code == 401
    r = client.get("/api/admin/users", headers=_auth(op))
    assert r.status_code == 200 and {u["user"] for u in r.json()["users"]} == {"u1", "u2"}
    assert "Dev" not in r.text                                                            # no memory content
    assert client.get("/metrics", headers=_auth(op)).status_code == 200
    assert client.get("/api/overview", headers=_auth(op)).status_code == 403              # and nothing else
    assert client.get("/api/admin/users/u1", headers=_auth(op)).json()["user"] == "u1"
    assert client.get("/api/admin/users/nobody", headers=_auth(op)).status_code == 404


def test_admin_not_an_ai_tool(api):
    from kb.api.mcp_bridge import build_tools
    assert not [t for t in build_tools(api.app) if "admin" in t or "metrics" in t]
