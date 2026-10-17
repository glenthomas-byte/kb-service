"""Step 5: AI task queue (plan 2.7, 2.11)."""
import threading

import pytest

from kb import config
from kb.services.errors import KbError
from kb.tasks import kinds, queue
from kb.tasks.queue import TaskPaths


def test_round_trip(user):
    t = queue.create(user, "test.echo", {"text": "abc"})
    assert t.status == "waiting" and "Reverse" in t.instructions and t.prompt_version == "1.0.0"
    [c] = queue.claim(user)
    assert c.id == t.id and c.status == "claimed" and c.executor == "client" and c.lease_until and c.attempts == 1
    out = queue.submit(user, t.id, {"reversed": "cba"}, model="claude-x", usage={"input": 120, "output": 9, "x": 1})
    assert out.task.status == "done" and out.task.model == "claude-x" and out.task.result == {"reversed": "cba"}
    assert out.task.usage == {"input": 120, "output": 9}                  # tokens kept when reported (Phase 9)
    tp = TaskPaths.for_user(user)
    assert not tp.open_path(t.id).exists() and list(tp.done.rglob(f"{t.id}.json"))
    assert queue.submit(user, t.id, {"reversed": "cba"}).task.status == "done"         # idempotent
    with pytest.raises(KbError) as e:
        queue.submit(user, t.id, {"reversed": "xyz"})
    assert e.value.code == "conflict"


def test_invalid_results_rejected_and_task_kept(user):
    t = queue.create(user, "test.echo", {"text": "abc"})
    queue.claim(user)
    for bad, words in [({"reversed": 5}, "is not of type"), ({"reversed": "cba", "extra": 1}, "Additional"),
                       ({}, "required"), ({"reversed": "abc"}, "should be 'cba'")]:
        with pytest.raises(KbError) as e:
            queue.submit(user, t.id, bad)
        assert e.value.code == "validation" and words in e.value.message
    assert queue.get(user, t.id).status == "claimed"
    assert queue.submit(user, t.id, {"reversed": "cba"}).task.status == "done"


def test_must_be_claimed_and_kind_known(user):
    t = queue.create(user, "test.echo", {"text": "a"})
    with pytest.raises(KbError) as e:
        queue.submit(user, t.id, {"reversed": "a"})
    assert e.value.code == "conflict" and "next_tasks" in e.value.hint
    with pytest.raises(KbError) as e:
        queue.create(user, "no.such.kind", {})
    assert e.value.code == "validation"


def test_lease_expiry_and_max_attempts(user, monkeypatch):
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: -1 if k == ("llm_tasks", "lease_seconds") else real_get(*k, **kw))
    t = queue.create(user, "test.echo", {"text": "a"})
    for attempt in (1, 2, 3):
        [c] = queue.claim(user)                      # the previous lease has already expired
        assert c.id == t.id and c.attempts == attempt
    assert queue.claim(user) == []                    # third expiry → failed
    assert queue.get(user, t.id).status == "failed"
    with pytest.raises(KbError):
        queue.submit(user, t.id, {"reversed": "a"})


def test_release(user):
    t = queue.create(user, "test.echo", {"text": "a"})
    queue.claim(user)
    assert queue.release(user, t.id).status == "waiting"
    assert queue.claim(user)[0].id == t.id


def test_two_claimers_never_share(user):
    ids = {queue.create(user, "test.echo", {"text": str(i)}).id for i in range(30)}
    got: list[list] = [[], []]

    def take(i):
        while True:
            batch = queue.claim(user, limit=3)
            if not batch:
                return
            got[i] += [t.id for t in batch]
    threads = [threading.Thread(target=take, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not set(got[0]) & set(got[1]) and set(got[0]) | set(got[1]) == ids


def test_on_done_creates_follow_up(user):
    kinds.register(kinds.Kind(name="test.chain", prompt="test.echo",
                              output_schema=kinds.get("test.echo").output_schema,
                              validate=lambda r, t: [],
                              on_done=lambda u, t: [queue.create(u, "test.echo", {"text": t.result["reversed"]})]))
    t = queue.create(user, "test.chain", {"text": "ab"})
    queue.claim(user)
    out = queue.submit(user, t.id, {"reversed": "ba"})
    assert len(out.follow_up) == 1 and out.follow_up[0].input == {"text": "ba"}


def test_summary_counts(user):
    for i in range(3):
        queue.create(user, "test.echo", {"text": str(i)})
    queue.claim(user, limit=1)
    assert queue.summary(user) == {"test.echo": {"claimed": 1, "waiting": 2}}


def test_a_failing_next_step_gives_the_task_back(user, monkeypatch):
    """Samples run 2: storing failed after the task was marked done, and the fixed result was refused."""
    from kb.services.errors import KbError
    from kb.tasks import kinds, queue
    t = queue.create(user, "test.echo", {"text": "ab"})
    queue.claim(user, task_ids=[t.id])
    k = kinds.get("test.echo")
    monkeypatch.setattr(k, "on_done", lambda u, task: (_ for _ in ()).throw(ValueError("bad date")))
    with pytest.raises(KbError, match="could not be stored: ValueError: bad date"):
        queue.submit(user, t.id, {"reversed": "ba"})
    assert queue.get(user, t.id).status == "claimed"
    monkeypatch.setattr(k, "on_done", lambda u, task: [])
    assert queue.submit(user, t.id, {"reversed": "ba"}).task.status == "done"
