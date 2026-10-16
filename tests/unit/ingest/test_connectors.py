"""Phase 3 step 6: connector framework, file connector, Slack option B (plan 3.7, 3.8, D-028)."""
import json
from datetime import timedelta

import pytest

from kb import timeutil
from kb.connectors import base
from kb.connectors import file as file_mod
from kb.connectors import slack as slack_mod
from kb.connectors.slack import SlackMessage, SlackThread
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content.layout import ContentPaths
from kb.jobs.sweep import sweep
from kb.services import context
from kb.services import connectors as conn_svc
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.store import files
from kb.store.commit import commit
from tests.conftest import cs, ent

T0 = 1791482624.0


def ts(minutes: float) -> str:
    return f"{T0 + minutes * 60:.6f}"


def msg(minute, name, text, **kw):
    return SlackMessage(ts=ts(minute), user_name=name, user_id="U" + name[:3].upper(), text=text, **kw)


@pytest.fixture
def setup(user, emb, tmp_path, monkeypatch):
    context.set_embedder(emb)
    monkeypatch.setenv("KB_IMPORTS_DIR", str(tmp_path / "imports"))
    e = {"dev": ent("person", "Dev Patel")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _src(user, sid):
    return src_mod.load(ContentPaths.for_user(user), sid)


# ---------------------------------------------------------------- Slack (option B)
def test_slack_thread_becomes_one_message(user, setup):
    t = SlackThread(thread_ts=ts(0), messages=[
        msg(1, "Ana Ruiz", "agreed, see <https://x.co/doc|the spec> and <https://x.co/raw>"),
        msg(0, "Dev Patel", "Moving the pricing review to <#C1|finance> — <@UANA> can you check?"),
        msg(2, "deploybot", "build passed", bot=True)])
    out = conn_svc.ingest_slack(user, "C42", "#pricing", [t])
    assert out.stored == 1 and out.skipped_bot_or_empty == 1 and out.cursor == ts(2)
    s = _src(user, out.items[0].source_id)
    assert s.text.splitlines() == [
        "[#pricing] thread started 2026-10-08 18:03 by @Dev Patel", f"source: slack C42 / {ts(0)}", "",
        "@Dev Patel: Moving the pricing review to #finance — @Ana Ruiz can you check?",
        "@Ana Ruiz: agreed, see the spec [link] and [link]"]
    assert s.channel == "slack" and s.external_id == f"C42/{ts(0)}/{ts(1)}" and s.context_ref == f"C42/{ts(0)}"
    assert s.author.name == "Dev Patel" and [p.name for p in s.participants] == ["Dev Patel", "Ana Ruiz"]
    assert {(m.entity_id, m.how) for m in s.mentions} == {(setup["dev"].id, "author")}
    assert content_store.load_manifest(ContentPaths.for_user(user)).cursors["slack:C42"] == ts(2)


def test_slack_resend_and_later_replies(user, setup):
    first = SlackThread(thread_ts=ts(0), messages=[msg(0, "Dev Patel", "Who owns the renewal?")])
    a = conn_svc.ingest_slack(user, "C42", "pricing", [first])
    again = conn_svc.ingest_slack(user, "C42", "pricing", [first])
    assert again.stored == 0 and again.duplicates == 1
    later = conn_svc.ingest_slack(user, "C42", "pricing", [SlackThread(thread_ts=ts(0), messages=[
        msg(30, "Ana Ruiz", "Dev does, from November.")])])
    s = _src(user, later.items[0].source_id)
    assert s.text.startswith("[#pricing] replies in thread of") and s.context_ref == f"C42/{ts(0)}"
    # older messages sent again never move the cursor back
    conn_svc.ingest_slack(user, "C42", "pricing", [first])
    assert later.cursor == ts(30) and base.get_cursor(ContentPaths.for_user(user), "slack:C42") == ts(30)
    # the replies' triage task shows the start of the thread
    tasks = task_svc.next_tasks(user, ["triage"], limit=10).tasks
    item = next(i for t in tasks for i in t.input["items"] if i["source"]["id"] == s.id)
    assert [m["source_id"] for m in item["thread"]] == [a.items[0].source_id]


def test_slack_long_arrival_is_split_and_limits(user, setup, monkeypatch):
    monkeypatch.setattr(slack_mod, "TEXT_MAX", 250)          # two messages per part
    t = SlackThread(thread_ts=ts(0), messages=[msg(i, "Dev Patel", f"update {i} " + "x" * 80) for i in range(5)])
    out = conn_svc.ingest_slack(user, "C1", "ops", [t])
    assert out.stored == 3
    texts = [_src(user, i.source_id).text for i in out.items]
    assert texts[0].startswith("[#ops] thread started") and texts[1].startswith("[#ops] replies in thread")
    many = [SlackThread(thread_ts=ts(i), messages=[msg(i, "Dev Patel", "hi")]) for i in range(201)]
    with pytest.raises(KbError, match="at most 200 threads"):
        conn_svc.ingest_slack(user, "C1", "ops", many)


def test_slack_over_rest(api, setup):
    r = api.post("/api/connectors/slack/ingest", json={"channel_id": "C7", "channel_name": "general", "threads": [
        {"thread_ts": ts(0), "messages": [{"ts": ts(0), "user_name": "Dev Patel", "text": "hello all"}]}]})
    assert r.status_code == 200 and r.json()["stored"] == 1
    assert api.get("/api/ingest/status").json()["cursors"]["slack:C7"] == ts(0)


# ---------------------------------------------------------------- file connector and the framework
def _write(user, name, rows):
    d = file_mod.folder(user)
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join(json.dumps(r) + "\n" for r in rows))


def test_file_connector_pages_and_resumes(user, setup, monkeypatch):
    monkeypatch.setattr(file_mod, "PAGE", 2)
    rows = [{"channel": "email", "text": f"note {i}", "external_id": f"m{i}"} for i in range(5)]
    _write(user, "mail.jsonl", rows)
    r = base.run(user, "file", "mail.jsonl")
    assert (r.pages, r.stored, r.cursor_after, r.error) == (4, 5, "5", None)       # 2 + 2 + 1 + empty
    _write(user, "mail.jsonl", rows + [{"channel": "email", "text": "note 5"}])
    r2 = base.run(user, "file", "mail.jsonl")
    assert (r2.stored, r2.duplicates, r2.cursor_before, r2.cursor_after) == (1, 0, "5", "6")


def test_failure_keeps_the_cursor_at_the_last_stored_page(user, setup, monkeypatch):
    monkeypatch.setattr(file_mod, "PAGE", 2)
    _write(user, "bad.jsonl", [{"text": "a"}, {"text": "b"}, {"text": "c"}, {"nonsense": 1}])
    r = base.run(user, "file", "bad.jsonl")
    assert r.stored == 2 and r.cursor_after == "2" and "line 4" in r.error
    jobs = content_store.load_manifest(ContentPaths.for_user(user)).jobs
    assert jobs[-1].name == "connector file" and jobs[-1].outcome == "failed"


def test_file_connector_reads_only_the_users_import_folder(user, setup, tmp_path):
    (tmp_path / "secret.jsonl").write_text('{"text": "x"}\n')
    for scope in ("../secret.jsonl", str(tmp_path / "secret.jsonl"), "missing.jsonl"):
        assert "import folder" in base.run(user, "file", scope).error
    with pytest.raises(KbError, match="no connector"):
        base.run(user, "nope", "x")


def test_sweep_runs_due_connectors(user, setup):
    _write(user, "notes.jsonl", [{"text": "from the file"}])
    cp = ContentPaths.for_user(user)
    files.write_json(cp.root / "connectors.json", {"file": {"scopes": ["notes.jsonl"], "every_minutes": 60}})
    now = timeutil.now_utc()
    r = sweep(user, now=now)
    assert (r.connector_runs, r.connector_stored, r.errors) == (1, 1, [])
    assert sweep(user, now=now + timedelta(minutes=10)).connector_runs == 0       # not due yet
    assert sweep(user, now=now + timedelta(minutes=61)).connector_runs == 1
