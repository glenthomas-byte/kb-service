"""The classify_correction task (plan 6.5): for callers without their own AI. The owner's words plus what they are
about (the answer and the facts it cited, or the entry) → the same operations a client AI would send to correct.
Checked and applied exactly like a client's changes; the submit reply carries the outcome."""
from kb import timeutil
from kb.correct import apply as apply_mod
from kb.correct import changes as ch
from kb.extract.extract import _card
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.store import nodes
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

KIND = "classify_correction"
CARDS_MAX = 10


def _answer(user_id: str, answer_id: str | None):
    if not answer_id:
        return None
    from kb.retrieve.answers import get_answer
    return get_answer(user_id, answer_id)


def create(user_id: str, text: str, answer_id: str | None = None, node_id: str | None = None) -> LLMTask:
    c = ctx(user_id)
    a = _answer(user_id, answer_id)
    ids = list(dict.fromkeys([*([node_id] if node_id else []), *(a.node_ids if a else [])]))[:CARDS_MAX]
    cache: dict[str, str] = {}
    cards = []
    for i in ids:
        try:
            e = nodes.load_node(c.kp, i)
        except nodes.NodeNotFound:
            continue
        card = _card(c.kp, e, cache)
        card["facts"] = [f for f in card["facts"]] + [
            {"link_id": l.id, "from": cache.get(l.from_id, "?"), "type": l.type, "to": cache.get(l.to_id, "?"),
             "status": l.status.value} for l in e.links if l.status.value == "proposed"
            and l.id not in {f["link_id"] for f in card["facts"]}]
        cards.append(card)
    if not cards:
        raise KbError("validation", "nothing to correct: give answer_id or node_id")
    d = timeutil.local_date(timeutil.now_utc())
    s = ch.schema_for(user_id)
    inp = {"owner_said": text, "today": {"date": d.isoformat(), "weekday": d.strftime("%A")},
           "answer": {"question": a.question, "answer": a.text, "cited": a.cited} if a else None,
           "entries": cards, "how_to": s["how_to"], "examples": s["examples"],
           "link_types": s["link_types"], "entity_types": s["entity_types"]}
    t = queue.create(user_id, KIND, inp, parent_ref={"answer_id": a.id if a else None, "node_id": node_id,
                                                      "text": text})
    return queue.claim(user_id, task_ids=[t.id], limit=1)[0]


def _parse(result: dict) -> ch.Changes:
    return ch.Changes.model_validate(result)


def validate(result: dict, task: LLMTask) -> list[str]:
    try:
        changes = _parse(result)
    except Exception as e:
        return [f"the changes do not fit the format: {str(e).splitlines()[0]}"]
    a = _answer(task.user_id, task.parent_ref.get("answer_id"))
    return ch.check(task.user_id, changes, a, task.parent_ref.get("node_id")).errors


def on_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    a = _answer(user_id, task.parent_ref.get("answer_id"))
    checked = ch.check(user_id, _parse(task.result), a, task.parent_ref.get("node_id"))
    out = apply_mod.apply(user_id, task.parent_ref["text"], checked, a, task.parent_ref.get("node_id"))
    task.parent_ref["correction"] = out.model_dump(mode="json", exclude={"answer_again"})
    if out.proposal_id:
        task.parent_ref["proposal_id"] = out.proposal_id
    return []


kinds_mod.register(kinds_mod.Kind(name=KIND, output_schema=ch.Changes.model_json_schema(by_alias=True),
                                  validate=validate, on_done=on_done))
