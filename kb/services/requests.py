"""Requests: every question asked of memory, newest first, and how each was searched (D-047, the web start page).

A request is one retrieve's material (kept retrieve.KEEP_DAYS): the breakdown, the context decision, what each
part found. Joined to the answer recorded from it (if any) and to its trace (the steps, with what each searched
and returned). A second, wider pass is shown under the first (retry_of)."""
from pydantic import BaseModel, Field

from kb import config, timeutil, trace
from kb.retrieve import answers as answers_mod
from kb.retrieve import retrieve as retrieve_mod
from kb.schema.models import Answer
from kb.services.context import ctx
from kb.services.errors import not_found
from kb.store import files


class AnswerBrief(BaseModel):
    id: str
    first_line: str
    confidence: float | None = None
    needs_clarification: str | None = None
    weak: bool = False                        # below retrieval.retry_below


class RequestRow(BaseModel):
    material_id: str
    question: str
    created_at: str
    channel: str | None = None                # where it came from: mcp, rest, web …
    searched: str = "every context"
    things: int = 0
    facts: int = 0
    meetings: int = 0
    passages: int = 0
    warnings: int = 0
    second_pass: str | None = None            # the wider pass's material id
    answer: AnswerBrief | None = None


class RequestsOut(BaseModel):
    requests: list[RequestRow]
    total: int
    kept_days: int = retrieve_mod.KEEP_DAYS


class RequestOut(BaseModel):
    material: retrieve_mod.Material
    trace: dict | None = None                 # the request's trace header and step_list
    answer: answers_mod.AnswerOut | None = None
    second_pass: str | None = None
    first_pass: str | None = None


def _materials(user_id: str) -> list[retrieve_mod.Material]:
    d = retrieve_mod._dir(user_id)
    out = [files.read_json(p, retrieve_mod.Material) for p in d.glob("*.json")] if d.exists() else []
    return sorted(out, key=lambda m: (m.created_at, m.material_id), reverse=True)


def _answers_by_material(user_id: str) -> dict[str, Answer]:
    out: dict[str, Answer] = {}
    for p in ctx(user_id).kp.record_files("answers"):
        a = files.read_json(p, Answer)
        if a.material_id and (a.material_id not in out or
                              timeutil.to_utc(a.created_at) > timeutil.to_utc(out[a.material_id].created_at)):
            out[a.material_id] = a
    return out


def _brief(a: Answer) -> AnswerBrief:
    below = float(config.get("retrieval", "retry_below", default=0.5))
    return AnswerBrief(id=a.id, first_line=a.text.strip().split("\n")[0][:240], confidence=a.confidence,
                       needs_clarification=a.needs_clarification,
                       weak=a.confidence is not None and a.confidence < below)


def list_requests(user_id: str, limit: int = 50, offset: int = 0) -> RequestsOut:
    every = _materials(user_id)
    retries = {m.retry_of: m.material_id for m in every if m.retry_of}
    firsts = [m for m in every if not m.retry_of]
    answers = _answers_by_material(user_id)
    rows = []
    for m in firsts[offset:offset + limit]:
        second = retries.get(m.material_id)
        a = answers.get(second) or answers.get(m.material_id)
        head = trace.load(user_id, m.trace_id) if m.trace_id else None
        rows.append(RequestRow(material_id=m.material_id, question=m.question, created_at=m.created_at,
                               channel=head.get("channel") if head else None, searched=m.searched,
                               things=len(m.things), facts=len(m.facts), meetings=len(m.encounters),
                               passages=len(m.passages), warnings=len(m.warnings), second_pass=second,
                               answer=_brief(a) if a else None))
    return RequestsOut(requests=rows, total=len(firsts))


def get_request(user_id: str, material_id: str) -> RequestOut:
    m = retrieve_mod.load(user_id, material_id)
    t = trace.load(user_id, m.trace_id) if m.trace_id else None
    every = _materials(user_id)
    second = next((x.material_id for x in every if x.retry_of == material_id), None)
    a = _answers_by_material(user_id).get(material_id)
    return RequestOut(material=m, trace=t, answer=answers_mod.get_answer(user_id, a.id) if a else None,
                      second_pass=second, first_pass=m.retry_of)


class UsersOut(BaseModel):
    users: list[str] = Field(default_factory=list)
    current: str
    can_switch: bool = False                  # local mode: the page may pick any user on this computer
