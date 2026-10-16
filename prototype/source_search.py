"""Search over the original messages (D-016): keyword (BM25) + meaning (vectors), fused, then re-ranked.

Backstop for facts extraction missed: a thread that produced no facts is still findable here.
Passages are cached in data/<user>/passages.npz and rebuilt when the set of sources changes.
"""
import hashlib
import math
import re
from collections import Counter

import numpy as np

import kbtrace
from store import LOCK, Store

PASSAGE_CHARS = 700
RRF_K = 60
RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"
_TOKEN = re.compile(r"[a-z0-9_]+(?:\.[a-z0-9_]+)*")
_STOP = set("a an the and or of to in on at for is are was were be by with from as it this that do does did "
            "how what why when where who which i me my we our you your use used should".split())
_reranker = None
_cache: dict = {}


def tokens(text: str) -> list[str]:
    out = []
    for t in _TOKEN.findall(text.lower()):
        if t in _STOP:
            continue
        out.append(t)
        if "." in t:  # main.revenue.agg_x also matches agg_x
            out.extend(p for p in t.split(".") if p not in _STOP)
    return out


def _passages(store: Store) -> list[dict]:
    """Split each non-noise source into ~PASSAGE_CHARS windows on line boundaries."""
    out = []
    for sid, s in sorted(store.d["sources"].items()):
        if s.get("tier") == "archive_noise" or s.get("error"):
            continue
        head = f"{s.get('title') or sid} ({s['received_at'][:10]})"
        meta = {"received_at": s["received_at"][:10], "channel": s["channel"], "domain": s["domain_truth"]}
        buf = ""
        for line in s["text"].splitlines():
            if buf and len(buf) + len(line) > PASSAGE_CHARS:
                out.append({"source_id": sid, "head": head, "text": buf.strip(), **meta})
                buf = ""
            buf += line + "\n"
        if buf.strip():
            out.append({"source_id": sid, "head": head, "text": buf.strip(), **meta})
    return out


def _index(store: Store) -> dict:
    from embed import embed
    with LOCK:
        ps = _passages(store)
        key = hashlib.sha256("".join(p["source_id"] + p["text"] for p in ps).encode()).hexdigest()
        if _cache.get("key") == key:
            return _cache
        path = store.dir / "passages.npz"
        vecs = None
        if path.exists():
            z = np.load(path, allow_pickle=False)
            if str(z["key"]) == key:
                vecs = z["vecs"]
        if vecs is None:
            vecs = embed([f"{p['head']}\n{p['text']}" for p in ps]) if ps else np.zeros((0, 384))
            np.savez(path, key=key, vecs=vecs)
        toks = [tokens(p["head"] + " " + p["text"]) for p in ps]
        df = Counter(t for ts in toks for t in set(ts))
        _cache.clear()
        _cache.update(key=key, passages=ps, vecs=vecs, toks=[Counter(t) for t in toks],
                      lens=[len(t) for t in toks], df=df, avgdl=(sum(map(len, toks)) / len(toks)) if toks else 1)
        return _cache


def _bm25(ix: dict, query_tokens: list[str], k1=1.5, b=0.75) -> np.ndarray:
    n = len(ix["passages"])
    scores = np.zeros(n)
    for t in set(query_tokens):
        if t not in ix["df"]:
            continue
        idf = math.log(1 + (n - ix["df"][t] + 0.5) / (ix["df"][t] + 0.5))
        for i, tf in enumerate(ix["toks"]):
            f = tf.get(t)
            if f:
                scores[i] += idf * f * (k1 + 1) / (f + k1 * (1 - b + b * ix["lens"][i] / ix["avgdl"]))
    return scores


def _hit(ix: dict, i: int, **scores) -> dict:
    p = ix["passages"][i]
    return {"passage": i, "source_id": p["source_id"], "source": p["head"], "snippet": p["text"][:160], **scores}


def _eligible(ix: dict, filters: dict | None) -> np.ndarray:
    """Passages allowed by the breakdown's constraints: sources, domain, received between from/to."""
    f = filters or {}
    ok = np.ones(len(ix["passages"]), dtype=bool)
    for i, p in enumerate(ix["passages"]):
        if (f.get("sources") and p["channel"] not in f["sources"]) or (f.get("domain") and p["domain"] != f["domain"]) \
                or (f.get("from") and p["received_at"] < f["from"]) or (f.get("to") and p["received_at"] > f["to"]):
            ok[i] = False
    return ok


def search(store: Store, question: str, expansions: list[str] = (), k: int = 6, pool: int = 30,
           filters: dict | None = None) -> list[dict]:
    """Keyword + vector over the eligible passages, reciprocal-rank fused, top `pool` re-ranked by a cross-encoder."""
    global _reranker
    from embed import embed
    with kbtrace.step("pipeline", "rank passages: keyword + meaning → combine → re-rank", k=k, pool=pool,
                      expansions=list(expansions)) as top:
        ix = _index(store)
        if not ix["passages"]:
            top["summary"] = "no passages"
            return []
        ok = _eligible(ix, filters)
        if filters and any(filters.values()):
            kbtrace.note(f"filters {{{', '.join(f'{k}={v}' for k, v in filters.items() if v)}}}: "
                         f"{int(ok.sum())} of {len(ok)} passages eligible")
        if not ok.any():
            top["summary"] = "no passages match the filters"
            return []
        q_tokens = tokens(question + " " + " ".join(expansions))
        with kbtrace.step("keyword_index", "BM25 over passages", query_tokens=q_tokens,
                          passages=len(ix["passages"])) as st:
            kw = np.where(ok, _bm25(ix, q_tokens), 0.0)
            order = [int(i) for i in np.argsort(-kw)[:pool] if kw[i] > 0]
            st["output"] = [_hit(ix, i, rank=r + 1, bm25=round(float(kw[i]), 3)) for r, i in enumerate(order[:15])]
            st["summary"] = f"{len(order)} passages matched; top {kw[order[0]]:.2f}" if order else "no keyword matches"
        with kbtrace.step("passage_vectors", "nearest passages by meaning", model="BAAI/bge-small-en-v1.5") as st:
            vs = np.where(ok, ix["vecs"] @ embed([question])[0], -np.inf)
            vorder = [int(i) for i in np.argsort(-vs)[:pool] if ok[i]]
            st["output"] = [_hit(ix, i, rank=r + 1, similarity=round(float(vs[i]), 3)) for r, i in enumerate(vorder[:15])]
            st["summary"] = f"top similarity {vs[vorder[0]]:.2f}"
        with kbtrace.step("fusion", "reciprocal rank fusion", k=RRF_K) as st:
            fused = Counter()
            for r, i in enumerate(order):
                fused[i] += 1 / (RRF_K + r + 1)
            for r, i in enumerate(vorder):
                fused[i] += 1 / (RRF_K + r + 1)
            top_ids = [i for i, _ in fused.most_common(pool)]
            kw_rank = {i: r + 1 for r, i in enumerate(order)}
            v_rank = {i: r + 1 for r, i in enumerate(vorder)}
            st["output"] = [_hit(ix, i, rrf=round(fused[i], 5), keyword_rank=kw_rank.get(i), vector_rank=v_rank.get(i))
                            for i in top_ids]
            st["summary"] = f"{len(top_ids)} candidates for re-ranking"
        with kbtrace.step("reranker", "cross-encoder re-rank", model=RERANK_MODEL, candidates=len(top_ids)) as st:
            if _reranker is None:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                _reranker = TextCrossEncoder(RERANK_MODEL)
            rr = list(_reranker.rerank(question, [ix["passages"][i]["text"] for i in top_ids]))
            ranked = sorted(zip(top_ids, rr), key=lambda x: -x[1])
            st["output"] = [_hit(ix, i, rerank=round(float(sc), 3), kept=n < k) for n, (i, sc) in enumerate(ranked)]
            st["summary"] = f"kept top {k}"
        out = [{**ix["passages"][i], "score": round(float(sc), 3), "keyword": round(float(kw[i]), 2)} for i, sc in ranked[:k]]
        top["output"] = [{"source_id": h["source_id"], "source": h["head"], "rerank": h["score"]} for h in out]
        top["summary"] = f"{len(out)} passages from {len({h['source_id'] for h in out})} messages"
        return out
