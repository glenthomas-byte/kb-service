"""Search over the original messages (D-016): keyword (BM25) + meaning (vectors), fused, then re-ranked.

Backstop for facts extraction missed: a thread that produced no facts is still findable here.
Passages are cached in data/<user>/passages.npz and rebuilt when the set of sources changes.
"""
import hashlib
import math
import re
from collections import Counter

import numpy as np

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
        buf = ""
        for line in s["text"].splitlines():
            if buf and len(buf) + len(line) > PASSAGE_CHARS:
                out.append({"source_id": sid, "head": head, "text": buf.strip()})
                buf = ""
            buf += line + "\n"
        if buf.strip():
            out.append({"source_id": sid, "head": head, "text": buf.strip()})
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


def search(store: Store, question: str, expansions: list[str] = (), k: int = 6, pool: int = 30) -> list[dict]:
    """Keyword + vector over passages, reciprocal-rank fused, top `pool` re-ranked by a cross-encoder."""
    global _reranker
    from embed import embed
    ix = _index(store)
    if not ix["passages"]:
        return []
    kw = _bm25(ix, tokens(question + " " + " ".join(expansions)))
    vs = ix["vecs"] @ embed([question])[0]
    fused = Counter()
    for scores, only_positive in ((kw, True), (vs, False)):
        for rank, i in enumerate(np.argsort(-scores)[:pool]):
            if only_positive and scores[i] <= 0:
                break
            fused[int(i)] += 1 / (RRF_K + rank + 1)
    top = [i for i, _ in fused.most_common(pool)]
    if _reranker is None:
        from fastembed.rerank.cross_encoder import TextCrossEncoder
        _reranker = TextCrossEncoder(RERANK_MODEL)
    rr = list(_reranker.rerank(question, [ix["passages"][i]["text"] for i in top]))
    order = sorted(zip(top, rr), key=lambda x: -x[1])[:k]
    return [{**ix["passages"][i], "score": round(float(s), 3), "keyword": round(float(kw[i]), 2)} for i, s in order]
