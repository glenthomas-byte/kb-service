"""Other ways facts come in (plan 4.9, 4.10, D-021, D-030 item 8). All go through the same path as the extract task —
checks (4.4), resolution (4.5), review by exception (4.6) — so a fact is treated the same whoever found it.

  propose_facts(source_id, result)   the caller's AI found facts in a message itself (e.g. after search_messages)
  reextract(source_id)               a new extract task for a message, with the current prompt (beside the old one)
  learn task                         facts from the passages an answer cited, focused on the question (Phase 5 starts
                                     these; each passage is learned from once)"""
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.extract import extract
from kb.ids import uuid7
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import files, nodes
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

LEARN = "learn"


def _source(c, source_id: str):
    try:
        return src_mod.load(c.cp, source_id)
    except KeyError:
        raise not_found(f"message {source_id}", "search_messages returns message ids") from None


# ---------------------------------------------------------------- propose_facts
class WaitingItem(BaseModel):
    id: str
    kind: str
    flags: list[str]


class ProposeFactsOut(BaseModel):
    proposal_id: str
    status: str                                    # auto_applied, or open while a duplicate check is pending
    created_link_ids: list[str] = Field(default_factory=list)
    claim_link_ids: list[str] = Field(default_factory=list)
    notes: list[dict] = Field(default_factory=list)  # what the checks changed or dropped, and why
    waiting: list[WaitingItem] = Field(default_factory=list)
    follow_up_tasks: list[LLMTask] = Field(default_factory=list)
    how_to: str | None = None


def _referenced_ids(result: dict) -> set[str]:
    refs = {e["ref"] for e in result.get("entities", [])}
    out = {e["existing_id"] for e in result.get("entities", []) if e.get("existing_id")}
    out |= {x for e in result.get("entities", []) for x in e.get("possible_same_as", [])}
    out |= {r for l in result.get("links", []) for r in (l.get("from_ref"), l.get("to_ref")) if r and r not in refs}
    out |= {r for ev in result.get("events", []) for r in [*ev.get("participants", []), ev.get("context_ref")]
            if r and r not in refs}
    return out


def _input_for(c, s, result: dict) -> dict:
    """The extract input for the message, plus cards for every known entity the caller referenced (the caller may
    know entities the candidate search did not surface)."""
    inp = extract.build_input(c.user_id, s)
    have = {x["id"] for x in inp["candidates"]} | ({inp["me"]["id"]} if inp.get("me") else set())
    cache: dict[str, str] = {}
    for i in sorted(_referenced_ids(result) - have):
        try:
            e = nodes.load_node(c.kp, i, follow_merges=False)
        except (nodes.NodeNotFound, ValueError):
            raise KbError("validation", f"{i} is not a known entry", "use find to look up ids, or give it as a new "
                                                                     "entity with a ref") from None
        if e.tombstone:
            raise KbError("validation", f"{i} was merged into {e.merged_into}" if e.merged_into else f"{i} is deleted",
                          "use the id it was merged into")
        inp["candidates"].append(extract._card(c.kp, e, cache))
    shown = {f["link_id"] for x in inp["candidates"] for f in x["facts"]}
    for inv in result.get("invalidations", []):
        if inv.get("link_id") not in shown:
            raise KbError("validation", f"fact {inv.get('link_id')} is not a current fact of any entry you referenced",
                          "reference both ends of the fact you want to end (get_node shows link ids)")
    return inp


def propose_facts(user_id: str, source_id: str, result: dict[str, Any], model: str | None = None) -> ProposeFactsOut:
    c = ctx(user_id)
    s = _source(c, source_id)
    now = timeutil.now_utc()
    from jsonschema import Draft202012Validator
    shape = [f"{'/'.join(str(x) for x in e.absolute_path) or 'result'}: {e.message}"
             for e in Draft202012Validator(extract.OUTPUT_SCHEMA).iter_errors(result)]
    if shape:                                       # check the shape before reading anything from it
        raise KbError("validation", "facts rejected: " + "; ".join(shape[:10]),
                      "use the extract format: entities, links, invalidations, events, no_facts_reason")
    inp = _input_for(c, s, result)
    task = LLMTask(id=uuid7(), user_id=user_id, kind=extract.KIND, instructions="(submitted directly by the client)",
                   prompt_version="client", input=inp, output_schema=extract.OUTPUT_SCHEMA, status="done",
                   executor="client", model=model, result=result, parent_ref={"source_ids": [s.id]},
                   created_at=now, done_at=now)
    errors = queue.check_result(task, result)
    if errors:
        raise KbError("validation", "facts rejected: " + "; ".join(errors[:10]),
                      "use the extract format (query_schema has none for this; see the extract task's output_schema)")
    with trace.step("pipeline", "facts proposed by the client", source_id=s.id):
        follow = extract.process(user_id, task, origin="user")
    from kb.services.review import _all_proposals, load_proposal
    p = load_proposal(c, task.parent_ref["proposal_id"])
    o = p.outcome or {}
    waiting = [WaitingItem(id=q.id, kind=q.kind, flags=q.flags) for q in _all_proposals(c)
               if q.parent_id == p.id and q.status == "open"]
    claimed = queue.claim(user_id, task_ids=[t.id for t in follow], limit=len(follow)) if follow else []
    from kb.services.tasks import HOW_TO
    return ProposeFactsOut(proposal_id=p.id, status=p.status, created_link_ids=o.get("created_link_ids", []),
                           claim_link_ids=o.get("claim_link_ids", []), notes=[n.model_dump() for n in p.notes],
                           waiting=waiting, follow_up_tasks=claimed, how_to=HOW_TO if claimed else None)


# ---------------------------------------------------------------- reextract
def reextract(user_id: str, source_id: str) -> LLMTask:
    """A fresh extract task for a message (any stage), handed to the caller. Its proposal sits beside the earlier
    one; facts stated again only add the message as a source once."""
    c = ctx(user_id)
    s = _source(c, source_id)
    t = queue.create(user_id, extract.KIND, extract.build_input(user_id, s),
                     parent_ref={"source_ids": [s.id], "reextract": True})
    return queue.claim(user_id, task_ids=[t.id], limit=1)[0]


# ---------------------------------------------------------------- learn (D-021)
def _learned_path(cp: ContentPaths):
    return cp.root / "learned.jsonl"                 # truth (append-only): passages already learned from


def learned(cp: ContentPaths) -> set[str]:
    return {r["chunk_id"] for r in files.read_jsonl(_learned_path(cp))}


def create_learn_task(user_id: str, source_id: str, chunk_ids: list[str], question: str,
                      entity_ids: list[str] | None = None) -> LLMTask | None:
    """Facts from the passages an answer cited, focused on the question. None when every passage was learned from
    already."""
    from kb.content.chunks import passages
    c = ctx(user_id)
    s = _source(c, source_id)
    done = learned(c.cp)
    chosen = [p for p in passages(s) if p.chunk_id in chunk_ids and p.chunk_id not in done]
    if not chosen:
        return None
    inp = extract.build_input(user_id, s)
    inp["source"]["text"] = "\n…\n".join(p.text for p in chosen)
    inp["question"] = question[:1000]
    first = [x for x in inp["candidates"] if x["id"] in set(entity_ids or [])]
    inp["candidates"] = first + [x for x in inp["candidates"] if x not in first]
    return queue.create(user_id, LEARN, inp, parent_ref={"source_ids": [s.id],
                                                          "chunk_ids": [p.chunk_id for p in chosen]})


def _learn_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    c = ctx(user_id)
    now = timeutil.iso(timeutil.now_utc())
    files.append_jsonl_many(_learned_path(c.cp), [{"chunk_id": i, "source_id": task.parent_ref["source_ids"][0],
                                                   "task_id": task.id, "at": now}
                                                  for i in task.parent_ref.get("chunk_ids", [])])
    return extract.process(user_id, task, origin="answer")


kinds_mod.register(kinds_mod.Kind(name=LEARN, output_schema=extract.OUTPUT_SCHEMA, validate=extract.validate,
                                  on_done=_learn_done))
