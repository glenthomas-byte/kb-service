"""record_answer (plan 5.8, 5.9, D-031 items 2 and 4, D-021): check an answer against the material it was written
from, add caveats, save it, and learn from the messages it relied on.

Checks (code):  every cited id must be in the material (else refused — nothing made up);
                an answer that cites nothing although the material had something is refused, unless it asks for
                clarification.
Caveats (code): cited facts that are unconfirmed claims; cited passages from messages not processed yet; possible
                duplicates among the things meant; ambiguous names.
Learning:       a cited passage from a processed message that no cited fact already comes from, with confidence ≥
                retrieval.learn_min_confidence → one learn task per message (Phase 4.9), handed back as follow-ups,
                so the next time the answer comes from a stored fact. Unprocessed messages are skipped: they get
                their own fact-finding anyway."""
from pydantic import BaseModel, Field

from kb import config, timeutil, trace
from kb.ids import uuid7
from kb.retrieve import retrieve as retrieve_mod
from kb.schema.models import Answer
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import nodes
from kb.store.commit import CommitSet, commit
from kb.services.context import embedder
from kb.tasks import queue
from kb.tasks.models import LLMTask

FOLLOW_UP_MAX = 3


class RecordOut(BaseModel):
    answer_id: str
    caveats: list[str] = Field(default_factory=list)
    learn_tasks: list[LLMTask] = Field(default_factory=list)      # do these now: they store what the answer used
    learn_tasks_waiting: int = 0
    how_to: str | None = None


def check(m: retrieve_mod.Material, answer: str, cited: list[str], needs_clarification: str | None) -> list[str]:
    errors = []
    unknown = [i for i in cited if i not in m.citable()]
    if unknown:
        errors.append(f"cited ids that were not in the material: {unknown[:10]} — cite only ids the material returned")
    if not answer.strip() and not needs_clarification:
        errors.append("the answer is empty")
    if m.citable() and not cited and not needs_clarification:
        errors.append("the answer cites nothing although the material had facts or messages — cite the ids you "
                      "used, or set needs_clarification")
    return errors


def caveats(m: retrieve_mod.Material, cited: list[str]) -> list[str]:
    out = []
    facts = {f.id: f for f in m.facts}
    passages = {p.id: p for p in m.passages}
    for i in cited:
        if i in facts and facts[i].status == "inferred":
            out.append(f"inferred (worked out, not stated): {facts[i].text}")
        elif i in facts and facts[i].status != "confirmed":
            out.append(f"unconfirmed: {facts[i].text}")
        if i in facts and facts[i].from_disputed_message:
            out.append(f"comes from a message you corrected before (one of its facts was wrong): {facts[i].text}")
        if i in passages and passages[i].disputed:
            out.append("comes from a message you corrected before (one of its facts was wrong) "
                       f"({passages[i].channel}, {(passages[i].received_at or '')[:10]})")
        enc = {e.id: e for e in m.encounters}
        if i in enc and enc[i].past_plan:
            out.append(f"was planned for {enc[i].occurred_on}, not confirmed: {enc[i].title or enc[i].kind}")
        elif i in enc and enc[i].status == "planned":
            out.append(f"planned, not happened yet: {enc[i].title or enc[i].kind} ({enc[i].occurred_on})")
        elif i in enc and enc[i].status == "cancelled":
            out.append(f"cancelled: {enc[i].title or enc[i].kind} ({enc[i].occurred_on})")
        if i in passages and passages[i].unprocessed:
            out.append(f"from a message not processed yet ({passages[i].channel}, {(passages[i].received_at or '')[:10]})")
    for r in m.resolved:
        for x in r.matches:
            if x.method == "possibly_same":
                same = next((y.name for y in r.matches if y.id == x.possibly_same_as), "?")
                out.append(f"{x.name} may be the same as {same} (not confirmed)")
        if r.ambiguous:
            shown = [x for x in r.matches if x.clear and x.method != "possibly_same"]
            same_names = len({x.name for x in shown}) < len(shown)
            out.append(f"'{r.text}' may mean " + "; ".join(
                f"{x.name} ({x.label})" if same_names and x.label and x.label != x.name else x.name for x in shown))
    return list(dict.fromkeys(out))


def _learn(user_id: str, m: retrieve_mod.Material, cited: list[str], confidence: float) -> list[LLMTask]:
    from kb.extract import direct
    if confidence < float(config.get("retrieval", "learn_min_confidence", default=0.7)):
        return []
    facts = {f.id: f for f in m.facts}
    fact_sources = {s for i in cited if i in facts for s in facts[i].source_ids}
    by_source: dict[str, list[str]] = {}
    for p in m.passages:
        if p.id in cited and not p.unprocessed and p.source_id not in fact_sources:
            by_source.setdefault(p.source_id, []).append(p.id)
    entities = [x.id for r in m.resolved for x in r.matches if x.method not in ("me", "possibly_same")]
    made = []
    for sid, chunks in by_source.items():
        t = direct.create_learn_task(user_id, sid, chunks, m.question, entities)
        if t is not None:
            made.append(t)
    return made


def record_answer(user_id: str, material_id: str, answer: str, cited: list[str], confidence: float,
                  needs_clarification: str | None = None, model: str | None = None, path: str = "retrieve",
                  executor: str = "client", claim: bool = True) -> RecordOut:
    """claim=False (the task loop): learn tasks are returned waiting; the submit reply hands them out."""
    c = ctx(user_id)
    try:
        confidence = float(confidence)
    except (TypeError, ValueError):
        raise KbError("validation", f"confidence must be a number from 0 to 1, not {confidence!r}") from None
    if not 0 <= confidence <= 1:
        raise KbError("validation", f"confidence must be from 0 to 1, not {confidence}")
    if needs_clarification is not None and not isinstance(needs_clarification, str):
        raise KbError("validation", "needs_clarification must be a question (text) or null")
    if not isinstance(cited, list) or not all(isinstance(i, str) for i in cited):
        raise KbError("validation", "cited must be a list of ids")
    m = retrieve_mod.load(user_id, material_id)
    cited = list(dict.fromkeys(cited))
    errors = check(m, answer, cited, needs_clarification)
    if errors:
        raise KbError("validation", "answer refused: " + "; ".join(errors), "fix the answer and call record_answer again")
    cur = trace.current()                       # the request recording it: part of the answer's path
    with trace.step("pipeline", "check and record the answer", material_id=material_id, cited=len(cited)) as st:
        cav = caveats(m, cited)
        learn = _learn(user_id, m, cited, confidence)
        facts = {f.id: f for f in m.facts}
        passages = {p.id: p for p in m.passages}
        encounters = {e.id: e for e in m.encounters}
        a = Answer(id=uuid7(), question=m.question, decomposition=m.plan, path=path, text=answer,
                   node_ids=[x.id for r in m.resolved for x in r.matches],
                   link_ids=list(dict.fromkeys(x for i in cited if i in facts     # an inferred fact: what it came from
                                               for x in (facts[i].inferred_from or [i]))),
                   chunk_ids=[i for i in cited if i in passages],
                   event_ids=[i for i in cited if i in encounters],
                   source_ids=sorted({*(s for i in cited if i in facts for s in facts[i].source_ids),
                                      *(passages[i].source_id for i in cited if i in passages),
                                      *(encounters[i].source_id for i in cited if i in encounters and
                                        encounters[i].source_id)}),
                   unprocessed_source_ids=sorted({passages[i].source_id for i in cited
                                                  if i in passages and passages[i].unprocessed}),
                   created_at=timeutil.now_utc(), search_messages=m.searched_messages, cited=cited,
                   confidence=confidence, caveats=cav, needs_clarification=needs_clarification,
                   material_id=material_id, wide=m.wide, executor=executor, model=model,
                   learn_task_ids=[t.id for t in learn],
                   trace_ids=[x for x in dict.fromkeys([m.trace_id, cur.id if cur else None]) if x])
        commit(CommitSet(user_id=user_id, reason=f"answer {a.id}", by="user", answers_upsert=[a]), embedder=embedder())
        if not claim:
            return RecordOut(answer_id=a.id, caveats=cav, learn_tasks=learn)
        claimed = queue.claim(user_id, task_ids=[t.id for t in learn[:FOLLOW_UP_MAX]],
                              limit=FOLLOW_UP_MAX) if learn else []
        st["output"] = {"answer_id": a.id, "caveats": cav, "learn_tasks": [t.id for t in learn]}
        st["summary"] = f"recorded; {len(cav)} caveat(s); {len(learn)} learn task(s)"
    from kb.services.tasks import HOW_TO
    return RecordOut(answer_id=a.id, caveats=cav, learn_tasks=claimed, learn_tasks_waiting=len(learn) - len(claimed),
                     how_to=HOW_TO if claimed else None)


class Citation(BaseModel):
    id: str
    kind: str                                  # fact | event | schedule | passage | unknown
    text: str
    removed: bool = False                      # the owner removed it since (its text is not shown)
    source_id: str | None = None               # the message it came from (one of them, for a fact)
    entry_ids: list[str] = Field(default_factory=list)


class AnswerOut(Answer):
    citations: list[Citation] = Field(default_factory=list)   # each cited id in words, as the answer saw it


def get_answer(user_id: str, answer_id: str) -> AnswerOut:
    """The answer, with every citation in words: from its material while that is kept, else from memory now."""
    c = ctx(user_id)
    p = c.kp.find_record("answers", answer_id)
    if not p.exists():
        raise not_found(f"answer {answer_id}")
    from kb.store import files
    a = files.read_json(p, Answer)
    try:
        m = retrieve_mod.load(user_id, a.material_id) if a.material_id else None
    except KbError:
        m = None
    return AnswerOut(**a.model_dump(), citations=[_unless_removed(c, _cite(c, m, i)) for i in a.cited])


def _unless_removed(c, cite: Citation) -> Citation:
    """A citation of something the owner removed since (Phase 13) says so instead of showing it."""
    from kb.content import sources as src_mod
    p = src_mod.locate(c.cp, cite.source_id) if cite.kind == "passage" and cite.source_id else None
    if p is not None and p.parent == c.cp.removed:
        return Citation(id=cite.id, kind="passage", text="a message that has since been removed", removed=True)
    gone = []
    for i in cite.entry_ids:
        try:
            gone += [e.name for e in [nodes.load_node(c.kp, i, follow_merges=False)]
                     if e.tombstone and not e.merged_into]
        except nodes.NodeNotFound:
            pass
    if gone:
        return Citation(id=cite.id, kind=cite.kind, text=f"a fact about {', '.join(gone)}, since removed", removed=True)
    return cite


def _cite(c, m, i: str) -> Citation:
    if m is not None:
        for f in m.facts:
            if f.id == i:
                return Citation(id=i, kind="fact", text=f.text, source_id=(f.source_ids or [None])[0],
                                entry_ids=[f.from_id, f.to_id])
        for e in m.encounters:
            if e.id == i:
                what = e.title or e.kind
                return Citation(id=i, kind="event", source_id=e.source_id,
                                text=f"{e.occurred_on} {what} ({e.status}) with {', '.join(e.people)}"
                                     + (f" · {e.context}" if e.context else ""))
        for s in m.schedules:
            if s.id == i:
                return Citation(id=i, kind="schedule", text=f"{s.title}: {s.rule}"
                                + (f" · next {', '.join(s.next_dates[:3])}" if s.next_dates else ""))
        for ps in m.passages:
            if ps.id == i:
                return Citation(id=i, kind="passage", text=ps.text[:600], source_id=ps.source_id)
    if ":" in i:                                                 # a passage, its material gone: the message
        from kb.content import sources as src_mod
        sid = i.split(":")[0]
        try:
            return Citation(id=i, kind="passage", text=src_mod.load(c.cp, sid).text[:600], source_id=sid)
        except KeyError:
            pass
    from kb.extract.apply import _find_link_owner
    from kb.services.review import _fact_line
    owner = _find_link_owner(c.kp, i, [])
    if owner is not None:
        l = next(x for x in owner.links if x.id == i)
        return Citation(id=i, kind="fact", text=_fact_line(c, owner.id, i), entry_ids=[l.from_id, l.to_id],
                        source_id=l.provenance[0].source_id if l.provenance else None)
    return Citation(id=i, kind="unknown", text="no longer in memory")
