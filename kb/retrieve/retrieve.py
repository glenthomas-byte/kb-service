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
          "fits, try retrieve again with wide=true.")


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
        raise not_found(f"material {material_id}", f"material is kept for {KEEP_DAYS} days; call retrieve again")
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


def retrieve(user_id: str, raw_plan: dict | qp.QueryPlan, search_messages: bool = True, wide: bool = False) -> Material:
    c = ctx(user_id)
    try:
        plan, warnings = qp.normalize(raw_plan, c.schema)
    except Exception as e:
        raise KbError("validation", f"the breakdown does not fit the format: {str(e).splitlines()[0]}",
                      "call query_schema for the format and examples") from None
    if not plan.mentions and not plan.question.strip() and not plan.expansions:
        raise KbError("validation", "the breakdown names nothing and has no question text",
                      "put the question in `question` and the things it names in `mentions`")
    with trace.step("pipeline", "retrieve: the material for an answer (no AI)", question=plan.question[:200],
                    wide=wide, search_messages=search_messages) as st:
        try:
            scope = contexts.Scope(c.kp, plan.constraints.context, split=c.split)
        except ValueError as e:
            warnings.append(f"{e}: every context was searched")
            plan.constraints.context = None
            scope = contexts.Scope(c.kp, split=c.split)
        for w in warnings:
            trace.note(w)
        resolved = resolve(user_id, plan, wide=wide, scope=scope)
        g = gather(user_id, plan, resolved, wide=wide)
        found = search(user_id, plan, resolved, wide=wide, scope=scope) if search_messages else None
        m = Material(material_id=uuid7(), question=plan.question, plan=qp.to_dict(plan), warnings=warnings,
                     resolved=resolved, things=g.things, facts=g.facts, encounters=g.encounters, schedules=g.schedules,
                     passages=found.passages if found else [], excluded_facts=g.excluded_facts,
                     notes=[*(r.note for r in resolved if r.note), *g.notes, *(found.notes if found else [])],
                     searched_messages=search_messages, wide=wide, created_at=timeutil.iso(timeutil.now_utc()),
                     trace_id=t.id if (t := trace.current()) else None)
        save(user_id, m)
        st["output"] = {"material_id": m.material_id, "facts": len(m.facts), "encounters": len(m.encounters),
                        "passages": len(m.passages), "warnings": warnings}
        st["summary"] = (f"{len(m.facts)} facts, {len(m.encounters)} encounters, {len(m.passages)} passages"
                         + (f" · {len(warnings)} warning(s)" if warnings else ""))
    return m
