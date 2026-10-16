"""Question answering (D-016, D-017), in stages:

  1 understand the question  → QueryPlan (server LLM via decompose, or supplied by the client)
  2 resolve mentions         → known things, by index lookup restricted to the mention's type
  3 gather facts             → facts about those things, filtered by relation / period / status
  4 search messages          → original-message passages, filtered by source / domain / message time
  5 build prompt + 6 write answer (LLM) → 7 check & retry (wider) → record

Routes: ask (1–7, server breaks the question down), ask_structured (2–7, client plan), retrieve (2–4, no LLM).
"""
import json
from datetime import date

import config
import kbtrace
import query_plan as qp
import schema
import source_search
from llm import load_prompt, render, structured_call
from pipeline import candidates
from rapidfuzz import fuzz, process
from store import LOCK, Store, new_id, now

ANSWER_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["answer", "cited_source_ids", "used_link_ids", "confidence", "needs_clarification"],
    "properties": {
        "answer": {"type": "string"},
        "cited_source_ids": {"type": "array", "items": {"type": "string"}},
        "used_link_ids": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
        "needs_clarification": {"type": ["string", "null"]},
    },
}
VECTOR_MIN = 0.6
MAX_OTHER_ENDS = 15


def find(store: Store, name: str, limit: int = 10) -> list[dict]:
    hits = candidates(store, name)[1:]
    if not hits:
        hits = [store.entity(i) for i, _ in store.vector_search(name, k=limit)]
    return [{"id": e["id"], "type": e["type"], "name": e["name"], "aliases": e["aliases"]} for e in hits[:limit]]


# ---------------------------------------------------------------- routes
# search_messages (D-016, default on): also search the original messages (stage 4) as a backup to stored facts.
def ask(store: Store, question: str, as_of: str | None = None, search_messages: bool = True) -> dict:
    plan, warnings = decompose(store, question, as_of)
    return _answer(store, plan, warnings, "server", search_messages)


def ask_structured(store: Store, raw_plan: dict, search_messages: bool = True) -> dict:
    plan, warnings = _client_plan(raw_plan)
    return _answer(store, plan, warnings, "client", search_messages)


def retrieve(store: Store, raw_plan: dict, search_messages: bool = True) -> dict:
    """Stages 2–4 only: the material an answer would be written from. No LLM call."""
    plan, warnings = _client_plan(raw_plan)
    m = _material(store, plan, wide=False, passages=6 if search_messages else 0)
    out = {"plan": qp.to_dict(plan), "plan_warnings": warnings, "search_messages": search_messages, **m["public"]}
    kbtrace.set_result(retrieved=len(out["facts"]) + len(out["passages"]))
    return out


# ---------------------------------------------------------------- 1 understand
def decompose(store: Store, question: str, as_of: str | None = None) -> tuple[qp.QueryPlan, list[str]]:
    with kbtrace.step("pipeline", "1 · understand the question (server LLM)", question=question) as st:
        today = date.fromisoformat(as_of) if as_of and qp.date_bounds(as_of)[0] == as_of else date.today()
        examples = "\n\n".join(
            f"Q: {e['question']}\nPlan: {json.dumps({k: v for k, v in e.items() if k != 'question'})}"
            for e in qp.EXAMPLES)
        body, meta = load_prompt("decompose")
        prompt = render(body, me_name=config.ME_NAME, today=today.isoformat(), weekday=today.strftime("%A"),
                        schema=schema.render(), examples=examples, question=question)
        out, _ = structured_call("decompose", prompt, "query_plan", qp.DECOMPOSE_SCHEMA, meta, {"question": question[:80]})
        plan, warnings = qp.normalize({"question": question, **out}, today.isoformat())
        if as_of and not plan.constraints.as_of:
            plan.constraints.as_of = as_of
        st["output"] = {"plan_source": "server", "plan": qp.to_dict(plan), "warnings": warnings}
        st["summary"] = qp.describe(plan)
        return plan, warnings


def _client_plan(raw: dict) -> tuple[qp.QueryPlan, list[str]]:
    with kbtrace.step("pipeline", "1 · understand the question (supplied by client — no server LLM)") as st:
        plan, warnings = qp.normalize(raw)
        for w in warnings:
            kbtrace.note(w)
        st["output"] = {"plan_source": "client", "plan": qp.to_dict(plan), "warnings": warnings}
        st["summary"] = qp.describe(plan)
        return plan, warnings


# ---------------------------------------------------------------- 2 resolve
def _resolve_one(store: Store, m: qp.Mention, wide: bool) -> dict:
    types = {m.type} if m.type else None
    with kbtrace.step("entity_match", f"look up '{m.text}'", text=m.text, type=m.type or "any", role=m.role) as st:
        if m.text == "me":
            st["output"], st["summary"] = [{"id": "me", "name": config.ME_NAME, "type": "person", "score": 100,
                                            "how": "the user"}], "the user"
            return {"mention": m.text, "type": m.type, "role": m.role, "matches": st["output"]}
        ok_type = lambda eid: (e := store.entity(eid)) is not None and (not types or e["type"] in types)
        matches, seen, wrong_type = [], set(), []

        def add(eid, score, how, possible=False):
            e = store.entity(eid)
            if not e or e["id"] in seen:
                return
            if not ok_type(e["id"]):
                wrong_type.append(f"{e['name']} ({e['type']})")
                return
            seen.add(e["id"])
            matches.append({"id": e["id"], "name": e["name"], "type": e["type"], "score": score, "how": how,
                            "possible": possible})

        for eid in store.lookup_exact(m.text):
            add(eid, 100, "exact name/alias")
        t = store.norm_name(m.text)
        if len(t) >= 3:  # nickname / longer-name candidates, flagged as possibly the same
            for key, ids in store.lookup_prefix(t).items():
                if key != t:
                    for eid in ids:
                        add(eid, 85, f"name starts with '{t}' ('{key}')", possible=bool(matches))
            for n in range(3, len(t)):  # stored name is a prefix of the mention ('devin' → 'dev')
                for eid in store.lookup_exact(t[:n]):
                    add(eid, 85, f"'{t[:n]}' is the start of '{t}'", possible=True)
        if not any(not x["possible"] for x in matches):
            keys = store.name_index()["keys"]  # prototype: scans name keys; real system: trigram/fuzzy index
            for key, score, _ in process.extract(t, keys, scorer=fuzz.ratio, score_cutoff=85, limit=5):
                for eid in store.name_index()["exact"][key]:
                    add(eid, round(score * 0.9, 1), f"spelled like '{key}' ({score:.0f}%)")
        if not matches or wide:
            for eid, sim in store.vector_search(m.text, k=5, types=types):
                if sim >= VECTOR_MIN:
                    add(eid, round(sim * 80, 1), f"meaning {sim:.2f}")
        if wrong_type and not matches:  # the type is a guess: if nothing of that type matched, accept others
            kbtrace.note(f"nothing of type '{m.type}' matched; accepting other types: {', '.join(wrong_type[:8])}")
            types = None
            for eid in store.lookup_exact(m.text):
                add(eid, 95, "exact name/alias (other type)")
            for key, ids in store.lookup_prefix(t).items():
                for eid in ids:
                    add(eid, 80, f"name starts with '{t}' ('{key}', other type)", possible=bool(matches))
        elif wrong_type:
            kbtrace.note(f"excluded, wrong type for '{m.type}': {', '.join(wrong_type[:8])}")
        matches.sort(key=lambda x: (x["possible"], -x["score"]))
        st["output"] = matches
        st["summary"] = (", ".join(f"{x['name']}{' (possible)' if x['possible'] else ''}" for x in matches[:4])
                         or "no match")
        return {"mention": m.text, "type": m.type, "role": m.role, "matches": matches}


def resolve(store: Store, plan: qp.QueryPlan, wide: bool = False) -> list[dict]:
    with kbtrace.step("pipeline", "2 · resolve mentions to known things", mentions=len(plan.mentions)) as st:
        out = [_resolve_one(store, m, wide) for m in plan.mentions]
        if not any(r["matches"] for r in out if r["mention"] != "me"):
            kbtrace.note("no named thing matched: falling back to meaning search over the whole question")
            hits = [{"id": i, "name": store.entity(i)["name"], "type": store.entity(i)["type"],
                     "score": round(s * 80, 1), "how": f"meaning {s:.2f}", "possible": False}
                    for i, s in store.vector_search(plan.question, k=6) if s >= VECTOR_MIN]
            out.append({"mention": "(whole question)", "type": None, "role": "subject", "matches": hits})
        target = plan.ask.target_type
        if target:  # the answer is an unnamed thing of this type: search for it by meaning
            with kbtrace.step("entity_vectors", f"find likely answers: things of type '{target}'",
                              query=plan.question, type=target) as ts:
                hits = [{"id": i, "name": store.entity(i)["name"], "type": target, "score": round(s * 80, 1),
                         "how": f"meaning {s:.2f}", "possible": False}
                        for i, s in store.vector_search(plan.question, k=5, types={target}) if s >= VECTOR_MIN]
                ts["output"], ts["summary"] = hits, ", ".join(h["name"] for h in hits) or "none"
            out.append({"mention": f"(answer: {target})", "type": target, "role": "answer", "matches": hits})
        st["output"] = [{"mention": r["mention"], "type": r["type"], "role": r["role"],
                         "matched": [x["name"] for x in r["matches"]]} for r in out]
        st["summary"] = " · ".join(f"{r['mention']} → {len(r['matches'])}" for r in out) or "no mentions"
        return out


# ---------------------------------------------------------------- 3 gather facts
def _fact_reason(l: dict, plan: qp.QueryPlan, wide: bool, today: str) -> str | None:
    """Why a link is excluded, or None to keep it."""
    if l["status"] == "retracted":
        return "never true (retracted)"
    if wide:
        return None
    c = plan.constraints
    if plan.ask.relation and l["type"] != plan.ask.relation:
        return f"not {plan.ask.relation}"
    lo, hi = qp.window_bounds(c.time)
    if (lo or hi) and not qp.could_overlap(l.get("valid_from"), l.get("valid_to"), lo, hi):
        return "outside the period"
    if c.as_of and not qp.could_overlap(l.get("valid_from"), l.get("valid_to"), c.as_of, c.as_of):
        return f"not true on {c.as_of}"
    ended = l.get("valid_to") and (qp.date_bounds(l["valid_to"])[1] or "9999") < (c.as_of or today)
    if c.status == "current" and ended:
        return "ended (asked for current)"
    if c.status == "ended" and not ended:
        return "still current (asked for ended)"
    return None


def _head(e: dict) -> str:
    """Entity without its links: the links shown are the filtered facts."""
    lines = [f"{e['name']} ({e['type']}) [{e['id']}]"]
    if e["aliases"]:
        lines.append("aliases: " + ", ".join(e["aliases"]))
    lines += [f"- {k}: {v}" for k, v in e["attributes"].items()]
    return "\n".join(lines)


def gather(store: Store, plan: qp.QueryPlan, resolved: list[dict], wide: bool = False) -> dict:
    today = date.today().isoformat()
    c = plan.constraints
    with kbtrace.step("pipeline", "3 · gather facts" + (" (wide: no relation/period/status filter)" if wide else ""),
                      relation=plan.ask.relation, period=qp.to_dict(plan)["constraints"]["time"],
                      as_of=c.as_of, status=c.status) as top:
        main = {x["id"] for r in resolved if r["role"] in ("subject", "object") for x in r["matches"]}
        context = {x["id"] for r in resolved if r["role"] == "context" for x in r["matches"]} - main
        answers = {x["id"] for r in resolved if r["role"] == "answer" for x in r["matches"]} - main - context
        if not main - {"me"} and context:
            kbtrace.note("no subject matched: using the context things as subjects")
            main, context = main | context, set()
        any_relation = plan.model_copy(update={"ask": plan.ask.model_copy(update={"relation": None})})
        with kbtrace.step("graph", "facts about the resolved things, filtered by the breakdown") as st:
            kept, excluded, relation_fallback = {}, {}, False

            def collect(ignore_relation=False):
                for eid in main:
                    for l in store.links_of(eid, include_inactive=True):
                        other = l["to_id"] if l["from_id"] == eid else l["from_id"]
                        if eid == "me" and other not in main | context and main - {"me"}:
                            continue  # the user's own links only where they meet other things asked about
                        why = _fact_reason(l, plan, wide, today)
                        if why and ignore_relation and why.startswith("not "):
                            why = None
                        if why:
                            excluded[why] = excluded.get(why, 0) + 1
                        else:
                            kept[l["id"]] = l
                for eid in answers:  # likely answers: their own facts, whatever the relation
                    for l in store.links_of(eid, include_inactive=True):
                        if not _fact_reason(l, any_relation, wide, today):
                            kept[l["id"]] = l
                for eid in context:  # context things contribute only links that touch a main thing
                    for l in store.links_of(eid, include_inactive=True):
                        if {l["from_id"], l["to_id"]} & main and not _fact_reason(l, plan, wide, today):
                            kept[l["id"]] = l

            collect()
            if plan.ask.relation and not wide and not any(l["type"] == plan.ask.relation for l in kept.values()) \
                    and not answers:
                kbtrace.note(f"no '{plan.ask.relation}' facts: kept facts of any relation instead")
                relation_fallback = True
                excluded.clear()
                collect(ignore_relation=True)
            facts = sorted(kept.values(), key=lambda l: (l.get("valid_from") or "", l["id"]))
            ends = [i for i in dict.fromkeys(x for l in facts for x in (l["from_id"], l["to_id"]))
                    if i not in main and i != "me"][:MAX_OTHER_ENDS]
            st["output"] = {"kept": [{"id": l["id"], "fact": store.link_line(l)} for l in facts],
                            "excluded": excluded, "relation_fallback": relation_fallback,
                            "other_ends": [store.entity(i)["name"] for i in ends if store.entity(i)]}
            st["summary"] = (f"{len(facts)} facts kept · excluded: "
                             + (", ".join(f"{n} {why}" for why, n in excluded.items()) or "none"))

        with kbtrace.step("graph", "encounters and source excerpts") as st:
            lo, hi = qp.window_bounds(c.time) if not wide else (None, None)
            evs = [ev for ev in store.d["events"]
                   if (main & set(ev["participants"]) or ev.get("context") in main)
                   and (not lo or ev["occurred_on"] >= lo) and (not hi or ev["occurred_on"] <= hi)][-30:]
            encounters = [{"occurred_on": ev["occurred_on"],
                           "people": [(store.entity(p) or {"name": "?"})["name"] for p in ev["participants"]],
                           "context": (store.entity(ev["context"]) or {}).get("name") if ev.get("context") else None,
                           "source_id": ev["source_id"]} for ev in evs]
            src_ids = list(dict.fromkeys([l["source_id"] for l in facts] + [e["source_id"] for e in encounters]))[:15]
            excerpts = [{"source_id": sid, "received_at": store.d["sources"][sid]["received_at"][:10],
                         "text": store.d["sources"][sid]["text"][:600]} for sid in src_ids if sid in store.d["sources"]]
            st["output"] = {"encounters": encounters, "excerpt_sources": src_ids}
            st["summary"] = f"{len(encounters)} encounters · {len(excerpts)} source excerpts"

        things = [store.entity(i) for i in dict.fromkeys(list(main) + list(answers) + list(context) + ends)
                  if store.entity(i)]
        top["summary"] = f"{len(facts)} facts about {len(main)} things · {len(encounters)} encounters"
        return {"things": things, "facts": facts, "encounters": encounters, "excerpts": excerpts,
                "excluded": excluded}


# ---------------------------------------------------------------- 2–4 together
def _material(store: Store, plan: qp.QueryPlan, wide: bool, passages: int) -> dict:
    resolved = resolve(store, plan, wide)
    g = gather(store, plan, resolved, wide)
    c = plan.constraints
    lo, hi = qp.window_bounds(c.message_time)
    expansions = plan.expansions + [n for r in resolved for x in r["matches"] if x["id"] != "me"
                                    for n in [x["name"]]]
    if passages:
        with kbtrace.step("pipeline", "4 · search original messages", sources=c.sources or "all", domain=c.domain,
                          received_from=lo, received_to=hi) as st:
            hits = source_search.search(store, plan.question, expansions, k=passages,
                                        filters={"sources": c.sources, "domain": c.domain, "from": lo, "to": hi})
            st["summary"] = f"{len(hits)} passages"
    else:
        hits = []
        with kbtrace.step("pipeline", "4 · search original messages — skipped (search_messages=false)") as st:
            st["summary"] = "stored facts only"
    public = {
        "resolved": resolved,
        "things": [{"id": e["id"], "name": e["name"], "type": e["type"], "aliases": e["aliases"],
                    "attributes": e["attributes"]} for e in g["things"]],
        "facts": [{"id": l["id"], "fact": store.link_line(l), "type": l["type"], "valid_from": l.get("valid_from"),
                   "valid_to": l.get("valid_to"), "source_id": l["source_id"]} for l in g["facts"]],
        "excluded_facts": g["excluded"],
        "encounters": g["encounters"],
        "excerpts": g["excerpts"],
        "passages": [{"source_id": h["source_id"], "source": h["head"], "rerank": h["score"], "text": h["text"]}
                     for h in hits],
    }
    public["source_ids"] = sorted({x["source_id"] for k in ("facts", "encounters", "excerpts", "passages")
                                   for x in public[k]})
    return {"public": public, "things": g["things"], "facts": g["facts"], "hits": hits, "searched": bool(passages)}


# ---------------------------------------------------------------- 5–7
def _compose(store: Store, plan: qp.QueryPlan, m: dict) -> dict:
    p = m["public"]
    with kbtrace.step("pipeline", "5 · build the prompt") as st:
        body, meta = load_prompt("answer")
        as_of = plan.constraints.as_of
        sections = {
            "plan": qp.describe(plan),
            "things": "\n\n".join(_head(e) for e in m["things"]) or "(nothing found)",
            "facts": "\n".join(store.link_line(l) for l in m["facts"]) or "(no facts matched)",
            "events": "\n".join(f"{e['occurred_on']}: {', '.join(e['people'])} @ {e['context'] or '-'} (src {e['source_id']})"
                                for e in p["encounters"]) or "(none)",
            "sources": "\n\n".join(f"[{x['source_id']}] received {x['received_at']}: {x['text']}" for x in p["excerpts"]) or "(none)",
            "originals": "\n\n".join(f"[{h['source_id']}] {h['head']}:\n{h['text']}" for h in m["hits"])
                         or ("(none)" if m.get("searched", True) else "(not searched for this question)"),
        }
        prompt = render(body, me_name=config.ME_NAME, today=as_of or date.today().isoformat(),
                        as_of_note=f" Answer as of {as_of}." if as_of else "", question=plan.question, **sections)
        st["output"] = {k: f"{len(v):,} chars" for k, v in sections.items()}
        st["summary"] = f"{len(prompt):,} chars"
    with kbtrace.step("pipeline", "6 · write the answer") as st:
        out, meta2 = structured_call("answer", prompt, "answer", ANSWER_SCHEMA, meta, {"question": plan.question[:80]})
        st["summary"] = f"confidence {out['confidence']} · cites {len(out['cited_source_ids'])}"
    return {"id": new_id("ans"), "question": plan.question, "as_of": plan.constraints.as_of,
            "entity_ids": sorted({e["id"] for e in m["things"]}), "passages": [h["source_id"] for h in m["hits"]],
            "created_at": now(), "model": meta2["model"], "prompt_version": meta2["prompt_version"], **out}


def _answer(store: Store, plan: qp.QueryPlan, warnings: list[str], plan_source: str, search_messages: bool) -> dict:
    rec = _compose(store, plan, _material(store, plan, wide=False, passages=6 if search_messages else 0))
    if rec["confidence"] < 0.5 or not rec["cited_source_ids"]:
        with kbtrace.step("pipeline", "7 · check & retry: wider search (no relation/period/status filter"
                          + (", 12 passages)" if search_messages else ")"),
                          reason=f"confidence {rec['confidence']} < 0.5 or nothing cited") as st:
            retry = _compose(store, plan, _material(store, plan, wide=True, passages=12 if search_messages else 0))
            retry["first_attempt"] = {k: rec[k] for k in ("answer", "confidence")}
            keep = retry["confidence"] >= rec["confidence"]
            st["summary"] = f"confidence {retry['confidence']} → {'kept' if keep else 'first attempt kept'}"
        if keep:
            rec = retry
    else:
        kbtrace.note("7 · check: confident and cites sources — no retry")
    rec.update(plan=qp.to_dict(plan), plan_source=plan_source, plan_warnings=warnings, search_messages=search_messages,
               trace_id=kbtrace.current().id if kbtrace.current() else None)
    kbtrace.set_result(answer_id=rec["id"])
    with LOCK:
        store.d["answers"][rec["id"]] = rec
        store.save()
    return rec
