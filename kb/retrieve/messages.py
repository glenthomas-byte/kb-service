"""Stage 4 — search the original messages for a question (plan 5.5, D-016, D-031 item 3).

Words + meaning over the Phase 3 indexes for the question, its expansions and the names of the things found,
inside message_time / sources / domain. First only the messages involving the things asked about (mentions index);
all messages when that gives fewer than `retrieval.widen_below` passages, or when they are in more than
`retrieval.restrict_max` messages (a busy entry such as the owner: the filter would cost more than it narrows). The fused top `rerank_pool` are re-ranked
by the local cross-encoder → top `passages`. Passages from messages not processed yet (inbox / staged) are marked."""
from pydantic import BaseModel, Field

from kb import config, timeutil, trace
from kb.content import mentions as mentions_mod
from kb.content import store as content_store
from kb.retrieve import query_plan as qp
from kb.retrieve import rerank
from kb.retrieve.resolve import Resolved
from kb.services.context import ctx, embedder

CANDIDATES = 50
PASSAGE_CHARS = 1200


class Passage(BaseModel):
    id: str                       # chunk id: "<source_id>:<n>"
    source_id: str
    channel: str
    received_at: str | None = None
    tier: str
    unprocessed: bool = False     # the message has not been through fact-finding yet
    disputed: bool = False        # the message had a fact the owner said was never true (D-032)
    text: str
    how_matched: list[str] = Field(default_factory=list)
    score: float = 0.0            # re-rank score (or fused score when re-ranking is off)


class Found(BaseModel):
    passages: list[Passage] = Field(default_factory=list)
    widened: bool = False
    notes: list[str] = Field(default_factory=list)


def _cfg(key: str, default: int) -> int:
    return int(config.get("retrieval", key, default=default))


def _bounds(w: qp.Window | None):
    lo, hi = qp.window_bounds(w)
    from datetime import datetime, timezone
    f = lambda d, end: datetime.fromisoformat(d).replace(tzinfo=timezone.utc, hour=23 if end else 0,
                                                         minute=59 if end else 0) if d else None
    return f(lo, False), f(hi, True)


def _search(c, query_words: str, query_meaning: str, source_ids, filters: dict, k: int,
            log: list | None = None) -> list[tuple]:
    """Fused (words + meaning) candidates: [(TextHit, fused score, how)]. log: each list's top hits are added (the
    request view: what the word index and the meaning search each returned)."""
    words = content_store.text_index(c.cp)
    word_hits = words.search(query_words, source_ids=source_ids, limit=k, **filters)
    emb = embedder()
    vec = content_store.vectors(c.cp, emb)
    since, until = filters.get("since"), filters.get("until")
    years = list(range(since.year, until.year + 1)) if since and until else None
    raw = vec.search_chunks(emb.embed([query_meaning])[0], k=k * 2, years=years, source_ids=source_ids)
    allowed = {h.chunk_id: h for h in words.search(None, chunk_ids=[r["chunk_id"] for r in raw],
                                                   source_ids=source_ids, limit=len(raw) or 1, **filters)}
    meaning = [allowed[r["chunk_id"]] for r in raw if r["chunk_id"] in allowed][:k]
    if log is not None:
        near = {r["chunk_id"]: r for r in raw}
        log.append({"limited_to_messages": len(source_ids) if source_ids is not None else None,
                    "words": {"query": query_words[:200], "hits": len(word_hits), "top": [
                        {"rank": i + 1, "id": h.chunk_id, "score": round(h.score, 3), "text": h.text[:80]}
                        for i, h in enumerate(word_hits[:10])]},
                    "meaning": {"query": query_meaning[:200], "nearest": len(raw), "in_filters": len(meaning),
                                "top": [{"rank": i + 1, "id": h.chunk_id, "text": h.text[:80],
                                         "similarity": round(float(near[h.chunk_id]["score"]), 4)}
                                        for i, h in enumerate(meaning[:10])]}})
    rrf = _cfg("rrf_k", 60)
    fused: dict[str, list] = {}
    for how, hits in (("words", word_hits), ("meaning", meaning)):
        for rank, h in enumerate(hits):
            f = fused.setdefault(h.chunk_id, [h, 0.0, []])
            f[1] += 1 / (rrf + rank + 1)
            f[2].append(how)
    return sorted((tuple(v) for v in fused.values()), key=lambda v: (-v[1], v[0].chunk_id))


def search(user_id: str, plan: qp.QueryPlan, resolved: list[Resolved], wide: bool = False, scope=None) -> Found:
    c = ctx(user_id)
    out = Found()
    cst = plan.constraints
    since, until = _bounds(cst.message_time)
    filters = {"since": since, "until": until, "channels": cst.sources or None, "domain": cst.domain,
               **(scope.filters() if scope is not None else {})}
    names = [m.name for r in resolved for m in r.matches if m.method != "me" and m.clear]
    query_words = " ".join([plan.question, *plan.expansions, *names, *(r.text for r in resolved if r.text != "me")])
    query_meaning = " ".join([plan.question, *plan.expansions])
    with trace.step("message_vectors", "search the original messages", sources=cst.sources or "all",
                    domain=cst.domain, received_from=str(since or ""), received_to=str(until or "")) as st:
        clear = {m.id for r in resolved for m in r.matches if m.method != "me" and m.clear}
        ids = [m.id for r in resolved for m in r.matches if m.method != "me" and (m.clear or (
            m.method == "possibly_same" and m.possibly_same_as in clear))]   # a loose match's twin never narrows
        restricted = None
        if ids and not wide:
            seen_ids: dict[str, None] = {}
            for i in dict.fromkeys(ids):
                for row in mentions_mod.sources(c.cp, i, since, until, cst.sources or None):
                    seen_ids.setdefault(row["source_id"])
            restricted = list(seen_ids)
            if len(restricted) > _cfg("restrict_max", 2000):     # a busy entry (the owner): the filter would cost
                out.notes.append(f"the things asked about are in {len(restricted)} messages: searched all messages")
                restricted = None                                  # more than it narrows
        log: list = []
        cands = _search(c, query_words, query_meaning, restricted, filters, CANDIDATES, log) if restricted != [] else []
        if restricted is not None and len(cands) < _cfg("widen_below", 3):
            out.widened = True
            out.notes.append(f"few passages among the messages of the things asked about ({len(cands)}): "
                             "searched all messages")
            seen = {h.chunk_id for h, *_ in cands}
            cands += [x for x in _search(c, query_words, query_meaning, None, filters, CANDIDATES, log)
                      if x[0].chunk_id not in seen]
        if scope is not None and scope.limited:                     # the caller's key (D-057 step 4)
            cands = [x for x in cands if scope.hit_ok(x[0])]
        pool = cands[:_cfg("rerank_pool", 30)]
        scores = rerank.score(plan.question + (" " + " ".join(plan.expansions) if plan.expansions else ""),
                              [h.text for h, *_ in pool])
        if scores is None:
            ranked = [(h, fused, how) for h, fused, how in pool]
            if rerank.name() != "none":
                out.notes.append("the re-ranking model is unavailable: passages are in search order")
        else:
            ranked = [(h, s, how) for (h, _, how), s in sorted(zip(pool, scores), key=lambda x: -x[1])]
        from kb.content import disputed as disputed_mod
        bad = disputed_mod.sources(c.cp)
        for h, s, how in ranked[:_cfg("passages", 6)]:
            out.passages.append(Passage(
                id=h.chunk_id, source_id=h.source_id, channel=h.channel, tier=h.tier,
                received_at=timeutil.iso(h.received_at) if h.received_at else None, unprocessed=h.tier != "archive",
                text=h.text[:PASSAGE_CHARS], how_matched=how, score=round(float(s), 4),
                disputed=h.source_id in bad))
        for n in out.notes:
            trace.note(n)
        st["output"] = [{"id": p.id, "score": p.score, "how": p.how_matched, "unprocessed": p.unprocessed,
                         "text": p.text[:80]} for p in out.passages]
        st["details"] = {"searches": log, "context_filter": {k: v for k, v in (scope.filters() if scope else {}).items()
                                                             if v},
                         "fused": [{"rank": i + 1, "id": h.chunk_id, "fused": round(f, 4), "how": how}
                                   for i, (h, f, how) in enumerate(cands[:10])],
                         "reranked": {"model": rerank.name(), "pool": len(pool), "scores": None if scores is None else
                                      [{"id": h.chunk_id, "score": round(float(s), 4)} for h, s, _ in ranked[:10]]}}
        st["summary"] = (f"{len(out.passages)} passages" + (" (searched all messages)" if out.widened else
                                                             " from the messages of the things asked about"
                                                             if restricted else ""))
    return out
