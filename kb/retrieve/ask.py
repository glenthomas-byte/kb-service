"""ask / ask_structured — the task loop (plan 5.1, 5.7, 5.8, D-022): for callers without their own reasoning (a web
page, a voice client) and for a server AI later. Same stages and checks as retrieve + record_answer.

  ask(question)          → a `decompose` task  → (submitted) retrieve → a `compose` task
  ask_structured(plan)   → retrieve → a `compose` task
  compose submitted      → citations checked (as record_answer); cites nothing or confidence < retrieval.retry_below
                           → ONE second pass: retrieve(wide) → a second `compose` task; else recorded, and its
                           learn tasks come back as follow-ups. The answer id is returned with the submit reply."""
from pydantic import BaseModel, Field

from kb import config, timeutil, trace
from kb.retrieve import answers
from kb.retrieve import conversation as conv
from kb.retrieve import query_plan as qp
from kb.retrieve import retrieve as retrieve_mod
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

DECOMPOSE, COMPOSE = "decompose", "compose"

_window = {"type": ["object", "null"], "additionalProperties": False, "required": ["from", "to"],
           "properties": {"from": {"type": ["string", "null"]}, "to": {"type": ["string", "null"]}}}
DECOMPOSE_SCHEMA = {   # types and relations are checked against the user's vocabulary by normalize, not here
    "type": "object", "additionalProperties": False,
    "required": ["question", "mentions", "ask", "constraints", "answer_shape", "expansions"],
    "properties": {
        "question": {"type": "string"},
        "mentions": {"type": "array", "maxItems": 12, "items": {
            "type": "object", "additionalProperties": False, "required": ["text", "type", "role"],
            "properties": {"text": {"type": "string"}, "type": {"type": ["string", "null"]},
                           "role": {"enum": qp.ROLES}}}},
        "ask": {"type": "object", "additionalProperties": False,
                "required": ["what", "relation", "attribute", "target_type"],
                "properties": {"what": {"type": "string"}, "relation": {"type": ["string", "null"]},
                               "attribute": {"type": ["string", "null"]}, "target_type": {"type": ["string", "null"]}}},
        "constraints": {"type": "object", "additionalProperties": False,
                        "required": ["time", "message_time", "as_of", "status", "sources", "domain", "context"],
                        "properties": {"time": _window, "message_time": _window,
                                       "as_of": {"type": ["string", "null"]}, "status": {"enum": qp.STATUSES},
                                       "sources": {"type": "array", "items": {"type": "string"}},
                                       "domain": {"type": ["string", "null"]},
                                       "context": {"type": ["string", "null"]}}},
        "answer_shape": {"enum": qp.ANSWER_SHAPES},
        "expansions": {"type": "array", "items": {"type": "string"}, "maxItems": 10},
    },
}
COMPOSE_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["answer", "cited", "confidence", "needs_clarification"],
    "properties": {"answer": {"type": "string", "maxLength": 8000},
                   "cited": {"type": "array", "items": {"type": "string"}, "maxItems": 100},
                   "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                   "needs_clarification": {"type": ["string", "null"], "maxLength": 500}},
}


class AskOut(BaseModel):
    tasks: list[LLMTask] = Field(default_factory=list)
    how_to: str = ("Do the task (instructions, input, output_schema) and submit_task the result. A decompose task "
                   "is followed by a compose task (its material carries context_memory: pass it with the next ask of this "
                   "conversation); the compose reply carries answer_id (get_answer shows it).")


def _today() -> dict:
    d = timeutil.local_date(timeutil.now_utc())
    return {"date": d.isoformat(), "weekday": d.strftime("%A")}


# ---------------------------------------------------------------- entry points
def ask(user_id: str, question: str, as_of: str | None = None, search_messages: bool = True,
        memory: conv.ContextMemory | None = None) -> AskOut:
    from kb.services import misc
    c = ctx(user_id)
    if not question.strip():
        raise KbError("validation", "the question is empty")
    qs = misc.query_schema(user_id)
    inp = {"question": question, "as_of": as_of, "today": _today(),
           "vocabulary": {k: qs[k] for k in ("entity_types", "link_types", "synonyms", "domains", "channels",
                                              "contexts")},
           "examples": qs["examples"]}
    t = queue.create(user_id, DECOMPOSE, inp, parent_ref={"search_messages": search_messages, "as_of": as_of,
                                                        "context_memory": memory.model_dump() if memory else None})
    return AskOut(tasks=queue.claim(user_id, task_ids=[t.id], limit=1))


def ask_structured(user_id: str, plan: dict | qp.QueryPlan, search_messages: bool = True,
                   memory: conv.ContextMemory | None = None) -> AskOut:
    m = retrieve_mod.retrieve(user_id, plan, search_messages, memory=memory)
    t = _compose_task(user_id, m, path="ask_structured")
    return AskOut(tasks=queue.claim(user_id, task_ids=[t.id], limit=1))


# ---------------------------------------------------------------- tasks
def _compose_task(user_id: str, m: retrieve_mod.Material, path: str, second: bool = False) -> LLMTask:
    plan, _ = qp.normalize(m.plan, ctx(user_id).schema)
    material = m.model_dump(mode="json", exclude={"how_to", "plan", "created_at", "material_id"})
    inp = {"question": m.question, "today": _today(), "reading": qp.describe(plan), "material": material}
    return queue.create(user_id, COMPOSE, inp, parent_ref={"material_id": m.material_id, "path": path,
                                                           "second_pass": second})


def _decompose_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    plan = dict(task.result)
    if task.parent_ref.get("as_of") and not plan["constraints"].get("as_of"):
        plan["constraints"]["as_of"] = task.parent_ref["as_of"]
    m = retrieve_mod.retrieve(user_id, plan, task.parent_ref.get("search_messages", True),
                              memory=task.parent_ref.get("context_memory"))
    return [_compose_task(user_id, m, path="ask")]


def _compose_validate(result: dict, task: LLMTask) -> list[str]:
    try:
        m = retrieve_mod.load(task.user_id, task.parent_ref["material_id"])
    except KbError as e:
        return [e.message]
    return answers.check(m, result["answer"], result["cited"], result["needs_clarification"])


def _compose_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    r = task.result
    m = retrieve_mod.load(user_id, task.parent_ref["material_id"])
    weak = (not r["cited"] or r["confidence"] < float(config.get("retrieval", "retry_below", default=0.5)))
    if weak and not r["needs_clarification"] and not task.parent_ref.get("second_pass") and not m.wide:
        with trace.step("pipeline", "second pass: wider material (no relation / period / status filters, all messages)",
                        first_confidence=r["confidence"], cited=len(r["cited"])):
            wide = retrieve_mod.retrieve(user_id, m.plan, m.searched_messages, wide=True, retry_of=m.material_id)
        return [_compose_task(user_id, wide, path=task.parent_ref.get("path", "ask"), second=True)]
    out = answers.record_answer(user_id, m.material_id, r["answer"], r["cited"], r["confidence"],
                                r["needs_clarification"], model=task.model, path=task.parent_ref.get("path", "ask"),
                                executor=task.executor or "client", claim=False)
    task.parent_ref["answer_id"] = out.answer_id               # returned with the submit reply
    task.parent_ref["caveats"] = out.caveats
    return out.learn_tasks                                     # waiting; the submit reply hands them out


kinds_mod.register(kinds_mod.Kind(name=DECOMPOSE, output_schema=DECOMPOSE_SCHEMA, on_done=_decompose_done))
kinds_mod.register(kinds_mod.Kind(name=COMPOSE, output_schema=COMPOSE_SCHEMA, validate=_compose_validate,
                                  on_done=_compose_done))
