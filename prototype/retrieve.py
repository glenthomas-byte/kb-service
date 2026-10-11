"""Question answering: find entities → gather neighbourhood (incl. history) → compose cited answer.
Simplified plan A.5: no decompose step; the answer model does the temporal reasoning over dated links."""
from datetime import date

import config
from llm import load_prompt, render, structured_call
from pipeline import candidates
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
    ents = candidates(store, question)[1: max_entities + 1]
    if not any(e for e in ents):
        ents = [store.entity(i) for i, _ in store.vector_search(question, k=max_entities)]
    ids = {e["id"] for e in ents}
    # one hop out, so "who do I know at Loomwork" reaches Theo/Raj via Loomwork's links
    neighbours = set()
    for e in ents:
        for l in store.links_of(e["id"], include_inactive=True):
            neighbours |= {l["from_id"], l["to_id"]}
    cards, src_ids = [], set()
    for eid in list(ids) + [n for n in neighbours if n not in ids][:12]:
        e = store.entity(eid)
        if e:
            cards.append(store.card(e, include_inactive=True))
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
    body, meta = load_prompt("answer")
    today = as_of or date.today().isoformat()
    prompt = render(body, me_name=config.ME_NAME, today=today,
                    as_of_note=f" Answer as of {as_of}." if as_of else "",
                    material="\n\n".join(cards) or "(nothing found)", events="\n".join(ev_lines) or "(none)",
                    sources="\n\n".join(excerpts) or "(none)", question=question)
    out, m = structured_call("answer", prompt, "answer", ANSWER_SCHEMA, meta, {"question": question[:80]})
    rec = {"id": new_id("ans"), "question": question, "as_of": as_of, "entity_ids": sorted(ids),
           "created_at": now(), "model": m["model"], "prompt_version": m["prompt_version"], **out}
    with LOCK:
        store.d["answers"][rec["id"]] = rec
        store.save()
    return rec
