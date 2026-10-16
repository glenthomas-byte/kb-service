"""Question answering: find entities → gather neighbourhood (incl. history) + search original messages
→ compose cited answer; one wider second pass if the first finds nothing (D-016).
Simplified plan A.5: no decompose step; the answer model does the temporal reasoning over dated links."""
from datetime import date

import config
from llm import load_prompt, render, structured_call
from pipeline import candidates
import kbtrace
import source_search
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


def find(store: Store, name: str, limit: int = 10) -> list[dict]:
    hits = candidates(store, name)[1:]
    if not hits:
        hits = [store.entity(i) for i, _ in store.vector_search(name, k=limit)]
    return [{"id": e["id"], "type": e["type"], "name": e["name"], "aliases": e["aliases"]} for e in hits[:limit]]


def ask(store: Store, question: str, as_of: str | None = None, max_entities: int = 8) -> dict:
    with kbtrace.step("pipeline", "answer attempt 1", entities=max_entities, passages=6) as st:
        rec = _ask(store, question, as_of, max_entities, passages=6)
        st["summary"] = f"confidence {rec['confidence']} · cited {len(rec['cited_source_ids'])}"
    if rec["confidence"] < 0.5 or not rec["cited_source_ids"]:  # second chance: wider search
        with kbtrace.step("pipeline", "answer attempt 2 (wider search)", entities=max_entities * 2, passages=12,
                          reason=f"confidence {rec['confidence']} < 0.5 or nothing cited") as st:
            retry = _ask(store, question, as_of, max_entities * 2, passages=12)
            retry["first_attempt"] = {k: rec[k] for k in ("answer", "confidence")}
            keep = retry["confidence"] >= rec["confidence"]
            st["summary"] = f"confidence {retry['confidence']} → {'kept' if keep else 'discarded; first attempt kept'}"
        if keep:
            rec = retry
    else:
        kbtrace.note("no second pass: first answer is confident and cites sources")
    rec["trace_id"] = (kbtrace.current().id if kbtrace.current() else None)
    kbtrace.set_result(answer_id=rec["id"])
    with LOCK:
        store.d["answers"][rec["id"]] = rec
        store.save()
    return rec


def _gather(store: Store, ents: list[dict], ids: set) -> tuple[list[str], list[str], list[str]]:
    """Entity cards (seeds + one hop), encounters and source excerpts for the answer prompt."""
    with kbtrace.step("graph", "walk one hop + collect facts, encounters, source excerpts", seeds=sorted(ids)) as st:
        # one hop out, so "who do I know at Loomwork" reaches Theo/Raj via Loomwork's links
        neighbours = set()
        for e in ents:
            for l in store.links_of(e["id"], include_inactive=True):
                neighbours |= {l["from_id"], l["to_id"]}
        shown = [eid for eid in list(ids) + [n for n in neighbours if n not in ids][:12] if store.entity(eid)]
        cards, src_ids = [], set()
        for eid in shown:
            cards.append(store.card(store.entity(eid), include_inactive=True))
            src_ids |= {l["source_id"] for l in store.links_of(eid, include_inactive=True)}
        evs = [ev for ev in store.d["events"] if ids & set(ev["participants"]) or ev.get("context") in ids][-30:]
        ev_lines = []
        for ev in evs:
            names = ", ".join((store.entity(p) or {"name": "?"})["name"] for p in ev["participants"])
            ctx = (store.entity(ev["context"]) or {"name": "-"})["name"] if ev.get("context") else "-"
            ev_lines.append(f"{ev['occurred_on']}: {names} @ {ctx} (src {ev['source_id']})")
            src_ids.add(ev["source_id"])
        excerpts = []
        for sid in sorted(src_ids)[:15]:
            s = store.d["sources"].get(sid)
            if s:
                excerpts.append(f"[{sid}] received {s['received_at'][:10]}: {s['text'][:600]}")
        row = lambda i: {"id": i, "name": store.entity(i)["name"], "type": store.entity(i)["type"]}
        facts = {l["id"]: store.link_line(l) for eid in shown for l in store.links_of(eid, include_inactive=True)}
        st["output"] = {"seed_entities": [row(i) for i in sorted(ids)],
                        "neighbours_added": [row(i) for i in shown if i not in ids],
                        "facts": [{"id": k, "fact": v} for k, v in sorted(facts.items())],
                        "encounters": ev_lines, "source_excerpts": sorted(src_ids)[:15]}
        st["summary"] = (f"{len(ids)} seeds + {len(shown) - len(ids)} neighbours · {len(facts)} facts · "
                         f"{len(ev_lines)} encounters · {len(excerpts)} source excerpts")
        return cards, ev_lines, excerpts


def _ask(store: Store, question: str, as_of: str | None, max_entities: int, passages: int) -> dict:
    ents = candidates(store, question)[1: max_entities + 1]
    if not any(e for e in ents):
        kbtrace.note("no name matches: falling back to entity vector search")
        ents = [store.entity(i) for i, _ in store.vector_search(question, k=max_entities)]
    ids = {e["id"] for e in ents}
    cards, ev_lines, excerpts = _gather(store, ents, ids)
    # original messages: catches facts extraction missed; entity names/aliases widen the keyword match
    expansions = [n for e in ents if e for n in [e["name"], *e["aliases"]]]
    hits = source_search.search(store, question, expansions, k=passages)
    originals = [f"[{h['source_id']}] {h['head']}:\n{h['text']}" for h in hits]
    body, meta = load_prompt("answer")
    today = as_of or date.today().isoformat()
    prompt = render(body, me_name=config.ME_NAME, today=today,
                    as_of_note=f" Answer as of {as_of}." if as_of else "",
                    material="\n\n".join(cards) or "(nothing found)", events="\n".join(ev_lines) or "(none)",
                    sources="\n\n".join(excerpts) or "(none)",
                    originals="\n\n".join(originals) or "(none)", question=question)
    out, m = structured_call("answer", prompt, "answer", ANSWER_SCHEMA, meta, {"question": question[:80]})
    return {"id": new_id("ans"), "question": question, "as_of": as_of, "entity_ids": sorted(ids),
            "passages": [h["source_id"] for h in hits], "created_at": now(), "model": m["model"],
            "prompt_version": m["prompt_version"], **out}
