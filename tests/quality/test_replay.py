"""Phase 9 step 3: replaying the personal set with its recording — no AI (plan 9.3, D-035 item 2)."""
import pytest

from kb.quality import report


pytestmark = pytest.mark.quality


@pytest.fixture
def run_out(personal):
    s, out, _ = personal
    return s, out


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
