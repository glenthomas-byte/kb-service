"""Phase 9 step 4: the gate — a replay of the personal set must not do worse than its baseline (plan 9.6)."""
import pytest

from kb.quality import gate
from tests.quality.conftest import SET, replay_personal

pytestmark = pytest.mark.quality


def test_the_personal_set_is_no_worse_than_its_baseline(personal):
    s, out, nums = personal
    worse = gate.check(SET, out, nums)
    assert worse == [], "quality dropped:\n" + "\n".join(worse)


def test_what_counts_as_worse(personal, tmp_path):
    s, out, nums = personal
    first_ok = next(r for r in out.results if r.ok)
    broken = out.model_copy(update={"results": [r.model_copy(update={"ok": False}) if r.id == first_ok.id else r
                                                for r in out.results if r.scope != "note_06"]})
    worse = gate.check(SET, broken, nums)
    assert any(w.startswith("now failing: " + first_ok.id) for w in worse)
    assert any(w.startswith("check gone: note_06") for w in worse)
    known = next(r for r in out.results if not r.ok)                       # a known failure that starts passing
    better = out.model_copy(update={"results": [r.model_copy(update={"ok": True}) if r.id == known.id else r
                                                for r in out.results]})
    assert gate.check(SET, better, nums) == []
    more_wrong = {**nums, "personal": {**nums["personal"], "wrong_merges": 1}}
    assert gate.check(SET, out, more_wrong) == ["personal: wrong_merges rose from 0 to 1"]


def test_breaking_a_code_check_fails_the_gate(tmp_path):
    """A bug in the quote check (every quote looks invented) drops the facts: the gate must notice."""
    s, out, nums = replay_personal(tmp_path, **{"kb.extract.checks.is_quote": lambda evidence, text: False})
    worse = gate.check(SET, out, nums)
    assert len(worse) > 20 and any("note_15 · fact · Dev -works_at-> ~rail" in w for w in worse)
