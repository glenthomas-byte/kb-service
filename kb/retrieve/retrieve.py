"""retrieve (plan 5.6, D-017, D-031): a question breakdown in, the material for the answer out — no AI.

  1 validate the breakdown (the user's vocabulary)     2 resolve: who or what is meant
  3 gather facts with reasons                           4 search the original messages (optional)

Every fact, encounter and passage carries an id the answer cites. The material is kept for 7 days
(users/<id>/answers/material/, operational, not git) so record_answer can check the citations (D-031 item 4)."""
from datetime import timedelta
from pathlib import Path

from pydantic import BaseModel, Field

from kb import contexts, timeutil, trace
from kb.ids import uuid7
from kb.retrieve import conversation as conv
from kb.retrieve import query_plan as qp
from kb.retrieve.gather import Encounter, Fact, Schedule, Thing, gather
from kb.retrieve.messages import Passage, search
from kb.retrieve.resolve import Resolved, resolve
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import files
from kb.store.layout import user_root

KEEP_DAYS = 7
HOW_TO = ("Answer from these items only. Lead with the direct answer, then one supporting sentence (when, from where, "
          "any change). Cite the ids you used (fact, encounter or passage ids). Say 'unconfirmed' for facts marked "
          "unconfirmed, and when an answer rests only on a message marked unprocessed; facts marked inferred were worked out "
          "from others by common knowledge (lives in Boulder, Boulder is in Colorado), not stated: say so. Events: planned ones have not "
          "happened (past_plan = the date passed, not confirmed); schedules give next_dates. If a name is ambiguous, answer "
          "for each or ask which one. Then call record_answer(material_id, answer, cited, confidence). If nothing "
          "fits, ask again (ask_memory) with wide=true. When `searched` names one context, say so in the answer. Keep "
          "context_memory and pass it, unchanged, with the next question of this conversation.")


class Material(BaseModel):
    material_id: str
    question: str
    plan: dict
    warnings: list[str] = Field(default_factory=list)
    resolved: list[Resolved] = Field(default_factory=list)
    things: list[Thing] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    encounters: list[Encounter] = Field(default_factory=list)
    schedules: list[Schedule] = Field(default_factory=list)
    passages: list[Passage] = Field(default_factory=list)
    excluded_facts: dict[str, int] = Field(default_factory=dict)
    notes: list[str] = Field(default_factory=list)
    searched_messages: bool = True
    wide: bool = False
    created_at: str = ""
    trace_id: str | None = None                 # the request that gathered it (the answer's path, Phase 11)
    searched: str = "every context"             # which context was searched, and why (say it when narrowed)
    context_memory: conv.ContextMemory = Field(default_factory=conv.ContextMemory)   # pass with the next question
    memory_in: conv.ContextMemory | None = None  # what the client passed (the request view)
    retry_of: str | None = None                 # the second, wider pass of this material
    how_to: str = HOW_TO

    def citable(self) -> set[str]:
        return {*(f.id for f in self.facts), *(e.id for e in self.encounters), *(s.id for s in self.schedules),
                *(p.id for p in self.passages)}


def _dir(user_id: str) -> Path:
    return user_root(user_id) / "answers" / "material"


def save(user_id: str, m: Material) -> None:
    files.write_json(_dir(user_id) / f"{m.material_id}.json", m)


def load(user_id: str, material_id: str) -> Material:
    p = _dir(user_id) / f"{material_id}.json"
    if not p.exists():
        raise not_found(f"material {material_id}", f"material is kept for {KEEP_DAYS} days; ask again")
    return files.read_json(p, Material)


def prune(user_id: str, now=None) -> int:
    """Remove material older than KEEP_DAYS (the sweep calls this)."""
    d = _dir(user_id)
    if not d.exists():
        return 0
    cutoff = ((now or timeutil.now_utc()) - timedelta(days=KEEP_DAYS)).timestamp()
    n = 0
    for p in d.glob("*.json"):
        if p.stat().st_mtime < cutoff:
            p.unlink()
            n += 1
    return n


def _came_from(c, cx, resolved: list[Resolved], passages: list[Passage]) -> str | None:
    """The context an answer's material came from (conversation.came_from): the messages of its best passages and
    the things meant (the owner's own entry left out)."""
    from kb.content import sources as src_mod
    from kb.store import nodes
    items = []
    for r in resolved:
        for m in r.matches:
            if m.clear and m.method != "me":
                try:
                    items.append(contexts.entity_context(cx, nodes.load_node(c.kp, m.id)))
                except nodes.NodeNotFound:
                    pass
    best = max((p.score for p in passages), default=0)
    strong = [p for p in passages if p.score >= best / 2] if best > 0 else passages   # not the loose look-alikes
    for sid in dict.fromkeys(p.source_id for p in strong):
        try:
            s_ = src_mod.load(c.cp, sid)
            items.append(cx.of_message(s_.account, s_.context))
        except (KeyError, OSError, ValueError):
            pass
    return conv.came_from(items)


def _outranks(c, plan, wide: bool, here: str) -> str | None:
    """A thing the question names that is only outside the remembered context (its text), else None."""
    from kb.retrieve.resolve import _in_scope
    scope = contexts.Scope(c.kp, here, split=c.split)
    for r in resolve(c.user_id, plan, wide=wide, scope=contexts.Scope(c.kp, split=c.split)):
        clear = [m for m in r.matches if m.clear]
        if clear and not any(m.method == "me" or _in_scope(c, scope, m.id) for m in clear):
            return r.text
    return None


def retrieve(user_id: str, raw_plan: dict | qp.QueryPlan, search_messages: bool = True, wide: bool = False,
             memory: conv.ContextMemory | dict | None = None, retry_of: str | None = None) -> Material:
    """memory: context_memory from the last material of this conversation (none: a new conversation). Which
    context is searched follows kb.retrieve.conversation."""
    c = ctx(user_id)
    try:
        plan, warnings = qp.normalize(raw_plan, c.schema)
    except Exception as e:
        raise KbError("validation", f"the breakdown does not fit the format: {str(e).splitlines()[0]}",
                      "see ask_memory's description for the format") from None
    if not plan.mentions and not plan.question.strip() and not plan.expansions:
        raise KbError("validation", "the breakdown names nothing and has no question text",
                      "put the question in `question` and the things it names in `mentions`")
    with trace.step("pipeline", "retrieve: the material for an answer (no AI)", question=plan.question[:200],
                    wide=wide, search_messages=search_messages) as st:
        cx = contexts.load(c.kp)
        given = conv.ContextMemory.model_validate(dict(memory) if memory else {})
        mem = None if wide else given.model_copy()                # a second, wider try leaves it as it was
        asked = (plan.constraints.context or "").strip().lower() or None
        if asked and asked != conv.ALL and (not cx.get(asked) or not contexts.reaches(cx, asked)):
            warnings.append(f"no context called {asked!r}: every context was searched")    # (or not this app's)
            asked = None
        outranked, notes, thing = False, [], None
        with trace.step("context", "which context to search", asked=plan.constraints.context,
                        memory_in=given.model_dump()) as cst:
            if asked == conv.ALL:
                here, why = None, "every context (you asked)"
                if mem:
                    conv.remember(mem, None, None)
            elif asked:
                here = cx.canonical(asked)
                why = f"{here} only (you said)"
                if mem:
                    conv.remember(mem, here, "owner")
            elif mem and mem.context and cx.get(mem.context) and contexts.reaches(cx, mem.context):
                here = cx.canonical(mem.context)
                if (thing := _outranks(c, plan, wide, here)) is not None:
                    why = f"every context: {thing!r} is not in {here}, so the remembered context was cleared"
                    here, outranked = None, True
                    conv.remember(mem, None, None)
                else:
                    why = (f"{here} only (remembered in this conversation: "
                           f"{'you said' if mem.set_by == 'owner' else 'the last answers came from it'})")
            else:
                here, why = None, "every context"
            cst["output"] = {"searched_in": here or "every context", "why": why, "outranked_by": thing}
            cst["summary"] = why
        for w in warnings:
            trace.note(w)

        def gather_in(cid):
            scope = contexts.Scope(c.kp, cid, split=c.split)
            plan.constraints.context = cid
            res = resolve(user_id, plan, wide=wide, scope=scope)
            return res, gather(user_id, plan, res, wide=wide, scope=scope), \
                (search(user_id, plan, res, wide=wide, scope=scope) if search_messages else None)

        resolved, g, found = gather_in(here)
        if here and not (g.facts or g.encounters or g.schedules or
                         any(set(p.how_matched) - {"meaning"} for p in (found.passages if found else []))):
            # nothing there, or only look-alikes by meaning
            notes.append(f"nothing found in {here}: every context was searched")
            with trace.step("context", f"nothing found in {here}: search every context") as cst:
                why += "; nothing there, so every context"
                cst["summary"] = why
            here = None
            resolved, g, found = gather_in(None)
        passages = found.passages if found else []
        if mem is not None:
            with trace.step("context", "remember for the next question") as cst:
                came = None
                if not asked and not outranked and mem.context is None:
                    came = _came_from(c, cx, resolved, passages)
                    if conv.count_answer(mem, came):
                        notes.append(f"the last {conv.STREAK} answers came from {mem.context}: it is remembered "
                                     "for this conversation")
                cst["output"] = {"this_answer_came_from": came, "memory_out": mem.model_dump()}
                cst["summary"] = f"remembered: {mem.context or 'nothing'}"
        m = Material(material_id=uuid7(), question=plan.question, plan=qp.to_dict(plan), warnings=warnings,
                     resolved=resolved, things=g.things, facts=g.facts, encounters=g.encounters, schedules=g.schedules,
                     passages=passages, excluded_facts=g.excluded_facts,
                     notes=[*(r.note for r in resolved if r.note), *g.notes, *(found.notes if found else []), *notes],
                     searched_messages=search_messages, wide=wide, created_at=timeutil.iso(timeutil.now_utc()),
                     trace_id=t.id if (t := trace.current()) else None,
                     searched=why, context_memory=mem or given, memory_in=given, retry_of=retry_of)
        save(user_id, m)
        st["output"] = {"material_id": m.material_id, "facts": len(m.facts), "encounters": len(m.encounters),
                        "passages": len(m.passages), "warnings": warnings, "searched": why}
        st["summary"] = (f"{len(m.facts)} facts, {len(m.encounters)} encounters, {len(m.passages)} passages"
                         + (f" · {len(warnings)} warning(s)" if warnings else ""))
    return m
