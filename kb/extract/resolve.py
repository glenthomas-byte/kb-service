"""Resolution — is it someone we know? (plan 4.5, D-018, D-015). Lookups only, never scans.

For each entity the AI proposed as new (or only possibly the same as a candidate):
  1 exact name or alias, same type, exactly one → match
  2 dotted names: the last segment ("vw_fact_reward_variants" ↔ "main.foundational.vw_fact_reward_variants") → match
  3 close but not exact → a `dedupe` AI task decides: the AI's possible_same_as, several exact matches, a name that
    starts the same (Dev / Devin), a first name (Arjun / Arjun Patel), near-spellings, meaning search ≥ 0.80
  4 a new business rule ≥ 0.92 similar in meaning to an existing rule → dedupe as in 3 (prototype finding 7)
Dedupe verdicts: same with confidence ≥ resolution.auto_merge_ceiling → match; same below it, or unsure → stored as
new with a suspected identity link (the merge waits for the owner); different → new + not_same_as.

Contexts (D-044 item 3): only entries of the message's context (and the owner's own entry) are candidates; a
match the AI made to an entry of another context is undone (stored as new there). The owner's own notes (no
account) are matched against every context."""
from kb import config, contexts, trace
from kb.schema.models import CheckNote, Proposal
from kb.services.context import ctx, embedder
from kb.store import names, nodes
from kb.store.vectors import EntityVectors
from kb.tasks import kinds as kinds_mod
from kb.tasks import queue
from kb.tasks.models import LLMTask

KIND = "dedupe"
CLOSE_MAX = 3
RULE_MIN = 0.92
AWAITING = "awaiting_dedupe"


def _cfg(key: str, default: float) -> float:
    return float(config.get("resolution", key, default=default))


def _keys(name: str, aliases: list[str]) -> list[str]:
    out = [name, *aliases]
    out += [n.rsplit(".", 1)[-1] for n in out if "." in n.strip(".")]       # dotted names: last segment
    out += [v for n in [name, *aliases] for v in names.variants(n)]         # "the …", "… (note)"
    return [k for k in dict.fromkeys(out) if names.name_key(k)]


def _dotted_same(a: str, b: str) -> bool:
    """One dotted name is the other with a longer prefix: vw_x ↔ main.foundational.vw_x (prototype finding 4)."""
    a, b = names.name_key(a), names.name_key(b)
    if "." not in a + b or a == b:
        return a == b and "." in a
    return a.endswith("." + b) or b.endswith("." + a)


def _live(kp, eid: str):
    try:
        e = nodes.load_node(kp, eid)
    except nodes.NodeNotFound:
        return None
    return None if e.tombstone else e


def resolve(user_id: str, p: Proposal) -> tuple[Proposal, list[dict]]:
    """Match what can be matched by lookups; return the pairs a dedupe task must judge."""
    c = ctx(user_id)
    p = p.model_copy(deep=True)
    notes = list(p.notes)
    pairs: list[dict] = []
    alias_min, vec_min = _cfg("alias_match_min", 0.92), _cfg("vector_candidate_min", 0.80)
    emb = None
    here = contexts.message_context(c.cp, contexts.load(c.kp), p.source_ids)
    allow = contexts.matcher(c.kp, here, c.split)
    for pe in p.entities:
        if pe.resolution.decision == "match" and pe.resolution.matched_id and here is not None:
            m = _live(c.kp, pe.resolution.matched_id)
            if m is not None and not allow(m):
                pe.resolution.decision, pe.resolution.matched_id = "new", None
                notes.append(CheckNote(item=f"entity {pe.ref}", rule="other_context", action="fixed",
                                       detail=f"{pe.name!r} matched an entry of another context: kept apart"))
        if pe.resolution.decision == "match" or pe.type == "unclassified":
            continue
        keys = _keys(pe.name, pe.aliases)
        hits = names.lookup_many(c.kp, keys, c.split)
        exact = list(dict.fromkeys(h.id for k in keys for h in hits.get(names.name_key(k), [])
                                   if h.type == pe.type and allow(h)))
        exact = [i for i in exact if _live(c.kp, i)]
        dotted = len(exact) == 1 and _dotted_same(pe.name, nodes.load_node(c.kp, exact[0]).name)
        if len(exact) == 1 and (dotted or not pe.resolution.candidates):
            direct = {h.id for k in [pe.name, *pe.aliases] for h in hits.get(names.name_key(k), [])
                      if h.via in ("name", "alias")}
            dotted_hit = {h.id for k in keys for h in hits.get(names.name_key(k), []) if h.via == "segment"}
            via = "exact_name" if exact[0] in direct else "dotted_name" if exact[0] in dotted_hit or dotted \
                else "name_variant"
            pe.resolution.decision, pe.resolution.matched_id = "match", exact[0]
            notes.append(CheckNote(item=f"entity {pe.ref}", rule=via, action="fixed",
                                   detail=f"{pe.name!r} is a known {pe.type}: matched"))
            continue
        close: dict[str, str] = {}
        for i, _s in pe.resolution.candidates:
            close.setdefault(i, "the AI thought it might be the same")
        for i in exact:
            close.setdefault(i, "same name")
        types = {pe.type}
        for k in keys:
            for es in names.prefix(c.kp, k, types, limit=5, split=c.split).values():
                for e in es:
                    close.setdefault(e.id, "a longer name that starts the same")
            for e, s in names.fuzzy(c.kp, k, types, min_sim=alias_min, split=c.split):
                close.setdefault(e.id, f"spelled almost the same ({s:.2f})")
        first = names.name_key(pe.name).split(" ")
        if pe.type == "person" and len(first) > 1:
            for h in names.lookup(c.kp, first[0], types, c.split):
                close.setdefault(h.id, "same first name")
        emb = emb or embedder()
        vec = EntityVectors(c.kp.vectors, emb.model_name, emb.dimensions)
        is_rule = pe.type == "business_rule"
        text = pe.name + (f". {pe.attributes.get('statement', '')}" if is_rule else "")
        for _t, i, score in vec.search(emb.embed([text])[0], k=5, type_=pe.type):
            if score >= (RULE_MIN if is_rule else vec_min):
                close.setdefault(i, f"{'a rule saying nearly the same' if is_rule else 'similar meaning'} ({score:.2f})")
        cands = []
        for i, why in close.items():
            e = _live(c.kp, i)
            if e is None or e.type != pe.type or not allow(e):
                continue
            cands.append(i)
            pairs.append({"pair_id": f"{pe.ref}|{i}", "ref": pe.ref, "candidate_id": i, "why": why})
            if len(cands) >= CLOSE_MAX:
                break
        pe.resolution.decision = "new"
        pe.resolution.candidates = [(i, 0.0) for i in cands]
        if cands:
            notes.append(CheckNote(item=f"entity {pe.ref}", rule="possible_duplicate", action="noted",
                                   detail=f"{pe.name!r} may be a known {pe.type}: duplicate check asked"))
    p.notes = notes
    if pairs and AWAITING not in p.flags:
        p.flags.append(AWAITING)
    return p, pairs


# ---------------------------------------------------------------- dedupe task
OUTPUT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["verdicts"],
    "properties": {"verdicts": {"type": "array", "minItems": 1, "items": {
        "type": "object", "additionalProperties": False, "required": ["pair_id", "verdict", "confidence", "reason"],
        "properties": {"pair_id": {"type": "string"}, "verdict": {"enum": ["same", "different", "unsure"]},
                       "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                       "reason": {"type": "string", "maxLength": 300}}}}}}


def create_task(user_id: str, p: Proposal, pairs: list[dict], source_text: str, reference_date: dict) -> LLMTask:
    from kb.extract.extract import _card
    c = ctx(user_id)
    cache: dict[str, str] = {}
    refs = {pe.ref: pe for pe in p.entities}
    facts = lambda ref: [l.evidence for l in p.links if ref in (l.from_ref, l.to_ref)][:5]
    items = []
    for x in pairs:
        pe = refs[x["ref"]]
        items.append({"pair_id": x["pair_id"], "why_asked": x["why"],
                      "new": {"type": pe.type, "name": pe.name, "aliases": pe.aliases, "attributes": pe.attributes,
                              "said_in_this_message": facts(x["ref"])},
                      "known": _card(c.kp, nodes.load_node(c.kp, x["candidate_id"]), cache)})
    t = queue.create(user_id, KIND, {"message": {"text": source_text[:4000], "reference_date": reference_date},
                                     "pairs": items}, parent_ref={"proposal_id": p.id, "source_ids": p.source_ids})
    trace.note(f"duplicate check task {t.id}: {len(items)} pair(s)")
    return t


def validate(result: dict, task: LLMTask) -> list[str]:
    want = sorted(x["pair_id"] for x in task.input["pairs"])
    got = sorted(v["pair_id"] for v in result["verdicts"])
    return [] if got == want else [f"give exactly one verdict for each pair: expected {want}, got {got}"]


def apply_verdicts(p: Proposal, verdicts: list[dict], ceiling: float) -> Proposal:
    p = p.model_copy(deep=True)
    by_ref: dict[str, list[dict]] = {}
    for v in verdicts:
        ref, cand = v["pair_id"].split("|", 1)
        by_ref.setdefault(ref, []).append({**v, "candidate_id": cand})
    for pe in p.entities:
        vs = by_ref.get(pe.ref)
        if not vs:
            continue
        sure = [v for v in vs if v["verdict"] == "same" and v["confidence"] >= ceiling]
        if len(sure) == 1:
            v = sure[0]
            pe.resolution.decision, pe.resolution.matched_id = "match", v["candidate_id"]
            action, detail = "fixed", f"same as {v['candidate_id']} ({v['confidence']}): {v['reason']}"
        else:
            pe.resolution.decision = "new"
            pe.resolution.suspected_same_as = [v["candidate_id"] for v in vs if v["verdict"] in ("same", "unsure")]
            pe.resolution.not_same_as = [v["candidate_id"] for v in vs if v["verdict"] == "different"]
            action = "held" if pe.resolution.suspected_same_as else "noted"
            detail = "; ".join(f"{v['verdict']} ({v['confidence']}): {v['reason']}" for v in vs)
        best = max(vs, key=lambda v: v["confidence"])
        pe.resolution.verdict_confidence, pe.resolution.verdict_reason = best["confidence"], best["reason"][:300]
        p.notes = [*p.notes, CheckNote(item=f"entity {pe.ref}", rule="duplicate_check", action=action,
                                       detail=detail[:300])]
    p.flags = [f for f in p.flags if f != AWAITING]
    return p


def on_done(user_id: str, task: LLMTask) -> list[LLMTask]:
    from kb.services.review import load_proposal, save_proposal
    c = ctx(user_id)
    with trace.step("pipeline", "apply duplicate-check verdicts", task_id=task.id) as st:
        p = load_proposal(c, task.parent_ref["proposal_id"])
        if p.status != "open" or AWAITING not in p.flags:
            st["summary"] = f"proposal is {p.status}; nothing to do"
            return []
        p = apply_verdicts(p, task.result["verdicts"], _cfg("auto_merge_ceiling", 0.97))
        save_proposal(user_id, p)
        st["output"] = [{"ref": pe.ref, "decision": pe.resolution.decision, "matched": pe.resolution.matched_id,
                         "suspected": pe.resolution.suspected_same_as} for pe in p.entities]
        st["summary"] = f"{len(task.result['verdicts'])} verdict(s) applied"
    from kb.extract.extract import after_resolution
    return after_resolution(user_id, p)


kinds_mod.register(kinds_mod.Kind(name=KIND, output_schema=OUTPUT_SCHEMA, validate=validate, on_done=on_done))
