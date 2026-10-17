"""Phase 9 step 1: the expectations format and loader (plan 9.1, D-035)."""
import textwrap
from pathlib import Path

import pytest

from kb.quality import expect, samples
from kb.quality.expect import ExpectationError, FactPattern

ROOT = Path(__file__).resolve().parents[3]

NOTES = """--- 01 | received 2026-08-04 | channel chat
Met Priya Raman at the Acme vendor summit in Denver today.

--- 02 | received 2026-08-05 | channel chat
lol ok
"""


def _set(tmp_path, body: str) -> Path:
    (tmp_path / "notes.txt").write_text(NOTES)
    p = tmp_path / "set.yaml"
    p.write_text("set: t\ndomain: personal\nmessages_file: notes.txt\nas_of: '2026-10-17'\n" + textwrap.dedent(body))
    return p


def test_the_personal_set_loads():
    s = expect.load(ROOT / "quality" / "personal" / "expected.yaml")
    assert s.count()["questions"] >= 20 and s.count()["message_checks"] >= 90
    assert {q.domain for q in s.questions} == {"personal"}
    assert len(samples.load(ROOT / "quality" / "personal" / "notes.txt")) == 27


def test_fact_patterns():
    f = FactPattern.parse("Priya Raman -works_at-> Acme | ended, to 2026-11, role~vendor")
    assert (f.frm.text, f.rel, f.to.text, f.status, f.valid_to, f.attrs) == \
        ("Priya Raman", ["works_at"], "Acme", "ended", "2026-11", {"role": "vendor"})
    g = FactPattern.parse("~Theo -*-> Austin | retracted, either")
    assert g.frm.contains and g.rel == ["*"] and g.either and g.status == "retracted"
    for bad in ("Priya works at Acme", "A -works_at-> B | maybe", "A -works_at-> B | to June"):
        with pytest.raises(ExpectationError):
            FactPattern.parse(bad)


def test_a_small_set_with_every_kind_of_check(tmp_path):
    s = expect.load(_set(tmp_path, """
        messages:
          note_01:
            entries: ["person: Priya Raman", "event|*: ~summit"]
            facts: ["Priya Raman -member_of-> ~summit | role~speak"]
            details: ["Priya Raman ~ vendor"]
            says: ["*: summit & Denver|Colorado"]
            different: [[Priya Raman, Priya Patel]]
            events: ["2026-08-04 * with Priya Raman | happened"]
          note_02: {nothing: true}
        questions:
          - id: Q1
            plan: {question: "Who is Priya?", mentions: [{text: Priya, type: person, role: subject}]}
            must_say: ["Acme|vendor"]
            must_cite: ["Priya Raman -member_of-> ~summit", "message note_01"]
        corrections:
          - id: K1
            ask_first: Q1
            owner_said: "Priya left Acme in November."
            operations: [{op: end_fact, link_id: "@fact Priya Raman -works_at-> Acme", ended: "2026-11"}]
            then: {facts: ["Priya Raman -works_at-> Acme | ended"]}
        """))
    assert s.count() == {"message_checks": 8, "questions": 1, "corrections": 1}
    assert s.messages["note_01"].says[0].parts == [["summit"], ["Denver", "Colorado"]]
    assert expect.refs_in(s.corrections[0].operations) == ["@fact Priya Raman -works_at-> Acme"]


@pytest.mark.parametrize("body,problem", [
    ("messages:\n  note_09: {nothing: true}\n", "not among the messages"),
    ("messages:\n  note_01: {facts: ['A -employs-> B']}\n", "unknown relation 'employs'"),
    ("messages:\n  note_01: {entries: ['spaceship: X']}\n", "unknown type 'spaceship'"),
    ("messages:\n  note_01: {facts: ['A works at B']}\n", "not a fact"),
    ("messages:\n  note_01: {same: [[A]]}\n", "pair of names"),
    ("questions:\n  - {id: Q, plan: {question: x, answer_shape: essay}}\n", "unknown answer_shape"),
    ("questions:\n  - {id: Q, plan: {question: x}}\n  - {id: Q, plan: {question: y}}\n", "used twice"),
    ("corrections:\n  - {id: K, owner_said: x, operations: [], ask_after: [Q9]}\n", "no question 'Q9'"),
    ("corrections:\n  - {id: K, owner_said: x, operations: [{op: end_fact, link_id: '@fact A -bosses-> B'}]}\n",
     "unknown relation 'bosses'"),
    ("messages: [\n", "not valid YAML"),
])
def test_badly_written_expectations_are_refused(tmp_path, body, problem):
    with pytest.raises(ExpectationError, match=problem):
        expect.load(_set(tmp_path, body))


def test_the_vocabulary_may_name_types_approved_during_the_set(tmp_path):
    body = "messages:\n  note_01: {entries: ['pet: Biscuit']}\n"
    with pytest.raises(ExpectationError, match="unknown type 'pet'"):
        expect.load(_set(tmp_path, body))
    assert expect.load(_set(tmp_path, "vocabulary: {entity_types: [pet]}\n" + body)).messages["note_01"].entries
