"""Phase 9 step 2: recordings — the AI's answers kept under keys that survive a replay (plan 9.2)."""
from pathlib import Path

from kb import timeutil
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.quality import expect, record
from kb.schema.models import Answer as AnswerRecord
from kb.services import context
from kb.services.ingest import ingest
from kb.store.commit import commit
from kb.tasks.models import LLMTask
from tests.conftest import cs, ent

NOTES = """--- 01 | received 2026-08-04 | channel chat
Met Priya Raman at the Acme vendor summit.

--- 02 | received 2026-08-05 | channel chat
Devin hit the game winner.
"""
SET = """set: t
domain: personal
messages_file: notes.txt
as_of: '2026-10-17'
questions:
  - id: Q1
    plan: {question: "Who is Priya?", mentions: [{text: Priya, type: person, role: subject}]}
"""


def _world(user, emb, tmp_path, names=("Priya Raman", "Dev")):
    context.set_embedder(emb)
    (tmp_path / "notes.txt").write_text(NOTES)
    (tmp_path / "set.yaml").write_text(SET)
    people = [ent("person", n) for n in names]
    commit(cs(user=user, entities_upsert=people), embedder=emb)
    out = ingest(user, [RawItem(text="Met Priya Raman at the Acme vendor summit.", external_id="note_01"),
                        RawItem(text="Devin hit the game winner.", external_id="note_02")])
    return expect.load(tmp_path / "set.yaml"), people, [i.source_id for i in out.items]


def _task(kind, input, result, **parent) -> LLMTask:
    now = timeutil.now_utc()
    return LLMTask(id=uuid7(), user_id="u1", kind=kind, instructions="", prompt_version="1.0.0", input=input,
                   output_schema={}, status="done", result=result, model="m", usage={"input": 5, "output": 2},
                   parent_ref=parent, created_at=now, done_at=now)


def _tasks(people, sids):
    priya, dev = people
    return [
        _task("triage", {"items": [{"source": {"id": s}} for s in sids]},
              {"items": [{"source_id": sids[0], "relevant": True}, {"source_id": sids[1], "relevant": True}]},
              source_ids=sids),
        _task("extract", {"source": {"id": sids[0]}, "candidates": [{"id": priya.id}]},
              {"entities": [{"ref": "n1", "existing_id": priya.id, "name": "Priya Raman"}]}, source_ids=[sids[0]]),
        _task("dedupe", {"pairs": [{"pair_id": f"n1|{dev.id}", "new": {"name": "Devin"},
                                    "known": {"id": dev.id, "name": "Dev"}}]},
              {"verdicts": [{"pair_id": f"n1|{dev.id}", "verdict": "unsure"}]}, source_ids=[sids[1]]),
        _task("decompose", {"question": "Who is Priya?"}, {"question": "Who is Priya?"}),
        _task("decompose", {"question": "Something else?"}, {"question": "Something else?"}),
    ]


def test_a_recording_keys_answers_by_message_and_question(user, emb, tmp_path):
    s, people, sids = _world(user, emb, tmp_path)
    rec = record.record(user, s, _tasks(people, sids))
    assert set(rec.answers) == {"triage:note_01", "triage:note_02", "extract:note_01", "dedupe:note_02:Devin|Dev",
                                "decompose:Who is Priya?"}
    assert rec.skipped == {"decompose": 1}                       # a question that is not in the set
    assert rec.answers["triage:note_02"].result == {"source_id": sids[1], "relevant": True}   # one batch, split
    assert rec.answers["extract:note_01"].usage == {"input": 5, "output": 2}
    assert rec.ids[people[0].id] == {"what": "entry", "type": "person", "name": "Priya Raman",
                                     "names": ["Priya Raman"]}                  # every name, for replays
    assert rec.ids[sids[0]] == {"what": "message", "title": "note_01",
                                "text": "Met Priya Raman at the Acme vendor summit."}   # text: untitled messages
    p = record.save(rec, tmp_path / "set.recording.json")
    assert record.load(p).answers == rec.answers


def test_recorded_answers_to_questions_are_kept_in_order(user, emb, tmp_path):
    s, people, sids = _world(user, emb, tmp_path)
    for text in ("Priya runs vendor ops at Acme.", "Priya is moving to Globex."):
        a = AnswerRecord(id=uuid7(), question="Who is Priya?", text=text, created_at=timeutil.now_utc(),
                         cited=[people[0].id])
        commit(cs(user=user, answers_upsert=[a]), embedder=emb)
    rec = record.record(user, s, [])
    got = rec.answers["answer:Who is Priya?"].result["answers"]
    assert [x["answer"] for x in got] == ["Priya runs vendor ops at Acme.", "Priya is moving to Globex."]


def test_the_digest_ignores_ids_but_not_content(user, emb, tmp_path):
    s, people, sids = _world(user, emb, tmp_path)
    lab = record.Labeller(user, {"note_01": "note_01", "note_02": "note_02"})
    other = ent("person", "Priya Raman")                         # the same name, a different id
    commit(cs(user=user, entities_upsert=[other]), embedder=emb)
    assert record.digest({"candidates": [people[0].id]}, lab) == record.digest({"candidates": [other.id]}, lab)
    assert record.digest({"candidates": [people[0].id]}, lab) != record.digest({"candidates": [people[1].id]}, lab)
    assert record.digest({"today": {"date": "2026-10-17"}, "x": 1}, lab) == \
        record.digest({"today": {"date": "2026-11-01"}, "x": 1}, lab)
