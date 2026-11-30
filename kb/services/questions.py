"""ask_memory (D-050): the one question action for AI apps. The app sends the user's question and its breakdown; the
memory runs retrieve (no AI) and saves the question, so every question shows on the web Home page. A question sent
without a breakdown is saved and sent back at once with the format (owner 2026-11-27: option A)."""
from datetime import timedelta

from kb import timeutil, trace
from kb.ids import uuid7
from kb.retrieve import query_plan as qp
from kb.retrieve import retrieve as retrieve_mod
from kb.services.errors import KbError

ASKED_NOTE = "no breakdown given: the AI app was asked for one"
ASKED_WINDOW = timedelta(minutes=30)        # a breakdown for the same question within this replaces the first row

FORMAT = (
    "plan: mentions = the things named, as written ({text, type, role}: 'me' for the user; type when clear: "
    + ", ".join(qp.ENTITY_TYPES) + "; role subject = what it is about, object = the other end asked about, "
    "context = a group / place / topic that narrows it); ask = {what: what is asked in plain words, relation: one of "
    + ", ".join(qp.LINK_TYPES) + " when one fits, attribute: a detail such as allergy, target_type: the type of an "
    "unnamed answer ('which table…')}; constraints = {time: {from, to} when the answer was TRUE or HAPPENED, "
    "message_time: only when asking what was SAID or WRITTEN at a time, as_of, status: current | ended | any, "
    "event_kinds, context}; answer_shape: value | list | count | timeline | summary | yes_no; expansions = other "
    "words for key terms (kid → child, son, daughter). Dates ISO, partial allowed (2026, 2026-06).")

HOW = (
    "Use this for ANY question about the user's life, work, people, plans or past. Put the user's question, in "
    "their words, in `question`, and break it down in `plan` — " + FORMAT + " Then answer from the returned items "
    "only, citing their ids, and call record_answer. Every question is saved so the owner can see how it was "
    "answered. A question without `plan` is sent back asking for one.")


def _asked_rows(user_id: str, question: str) -> list:
    d = retrieve_mod._dir(user_id)
    if not d.exists():
        return []
    cutoff = timeutil.now_utc() - ASKED_WINDOW
    out = []
    for p in d.glob("*.json"):
        try:
            m = retrieve_mod.load(user_id, p.stem)
        except Exception:
            continue
        if m.question == question and ASKED_NOTE in m.notes and not m.facts and not m.passages \
                and timeutil.to_utc(timeutil.parse(m.created_at)) >= cutoff:
            out.append(p)
    return out


def ask_memory(user_id: str, question: str, plan: qp.Breakdown | None, wide: bool = False, memory=None):
    question = question.strip()
    if not question:
        raise KbError("validation", "question is empty", "put the user's question in `question`")
    if plan is None:
        m = retrieve_mod.Material(material_id=uuid7(), question=question, plan={"question": question},
                                  notes=[ASKED_NOTE], searched_messages=False,
                                  created_at=timeutil.iso(timeutil.now_utc()),
                                  trace_id=t.id if (t := trace.current()) else None, searched="nothing yet")
        retrieve_mod.save(user_id, m)
        raise KbError("validation", "ask_memory needs the question broken down",
                      "call ask_memory again with the same `question` and a `plan` — " + FORMAT)
    for p in _asked_rows(user_id, question):     # the first, sent-back call is replaced by this one on Home
        p.unlink(missing_ok=True)
    raw = plan.model_dump(by_alias=True)
    raw["question"] = question
    return retrieve_mod.retrieve(user_id, raw, True, wide, memory)
