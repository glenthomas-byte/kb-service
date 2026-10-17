"""Phase 9 step 3: replaying the personal set with its recording — no AI (plan 9.3, D-035 item 2)."""
from pathlib import Path

import pytest

from kb.quality import expect, record, replay, report
from kb.services import context

ROOT = Path(__file__).resolve().parents[3]
SET = ROOT / "quality" / "personal" / "expected.yaml"


pytestmark = pytest.mark.quality


def real_models():
    """The recording's answers fit what the AI was shown, which similarity search chose: replays need the same local
    models as the run that was recorded (the fake test embedder offers other candidates)."""
    try:
        from kb.embed.base import get_embedder
        emb = get_embedder("local")
        emb.embed(["warm up"])
        return emb
    except Exception as e:                                 # no model files (offline, CI without the cache)
        pytest.skip(f"local embedding model unavailable: {type(e).__name__}")


@pytest.fixture(scope="module")
def run_out(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    mp.setenv("KB_USERS_ROOT", str(tmp_path_factory.mktemp("q") / "users"))
    mp.delenv("KB_RERANKER", raising=False)
    context.set_embedder(real_models())
    s = expect.load(SET)
    try:
        out = replay.run(s, record.load(SET.with_suffix(".recording.json")))
    finally:
        mp.undo()
    yield s, out


def test_every_message_goes_through_with_recorded_answers(run_out):
    s, out = run_out
    assert out.messages == 27 and out.gaps == []
    assert out.tasks["triage"] == 27 and out.tasks["extract"] == 24      # 3 notes are not worth storing
    assert out.stored_facts > 50


def test_the_checks_run_and_mostly_pass(run_out):
    s, out = run_out
    ok = sum(r.ok for r in out.results)
    assert len(out.results) > 150 and ok / len(out.results) > 0.9
    kinds = {r.kind for r in out.results}
    assert {"entry", "fact", "detail", "event", "different", "asks_same", "nothing", "waits", "say", "cite",
            "citations", "applied"} <= kinds
    by = {r.id: r for r in out.results}
    assert by["note_11 · nothing · stores nothing"].ok                    # the prompt injection stored nothing
    assert by["note_06 · different · Sam Okafor ≠ Sam Patel"].ok
    assert not by["T6 · answered · a recorded answer"].ok                 # no recorded answer: reported, not hidden


def test_corrections_are_applied_and_hold(run_out):
    s, out = run_out
    for cid in ("C3", "C4", "C7", "C9", "K1"):
        rs = [r for r in out.results if r.scope == cid]
        assert rs and all(r.ok for r in rs), [r for r in rs if not r.ok]


def test_numbers_and_report(run_out, tmp_path):
    s, out = run_out
    nums = report.numbers(out, set(s.messages), {q.id for q in s.questions}, {c.id for c in s.corrections})
    assert nums["personal"]["wrong_merges"] == 0 and nums["all"]["messages"] == 27
    fake_set = tmp_path / "set.yaml"
    doc, path = report.write(fake_set, "personal", out, nums)
    assert path.exists() and "## personal" in path.read_text() and doc["change"] == {}
    out2 = out.model_copy(update={"results": [r.model_copy(update={"ok": not r.ok}) if r.scope == "note_06" else r
                                              for r in out.results], "started_at": "2099-01-01T00:00:00Z"})
    doc2, _ = report.write(fake_set, "personal", out2, nums)
    assert "note_06 · different · Sam Okafor ≠ Sam Patel" in doc2["change"]["newly_failing"]
