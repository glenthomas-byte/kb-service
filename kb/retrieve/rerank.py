"""Re-ranking passages with a small local cross-encoder (plan 5.5, D-016): no AI cost, runs on this machine.
`retrieval.reranker` names the fastembed model; "none" keeps the fused order; "fake" (tests) scores word overlap.
KB_RERANKER overrides the setting. If the model cannot be loaded, the fused order is kept and a note says so."""
import os
import re
import threading

from kb import config
from kb.logging import get_logger

log = get_logger(__name__)
_model = None
_lock = threading.Lock()


def name() -> str:
    return os.environ.get("KB_RERANKER") or str(config.get("retrieval", "reranker", default="none"))


def _fake(query: str, texts: list[str]) -> list[float]:
    q = set(re.findall(r"\w+", query.lower()))
    return [float(len(q & set(re.findall(r"\w+", t.lower())))) for t in texts]


def score(query: str, texts: list[str]) -> list[float] | None:
    """A relevance score per text (higher is better), or None when re-ranking is off or unavailable."""
    global _model
    n = name()
    if not texts or n == "none":
        return None
    if n == "fake":
        return _fake(query, texts)
    with _lock:
        if _model is None:
            try:
                from fastembed.rerank.cross_encoder import TextCrossEncoder
                _model = TextCrossEncoder(n)
            except Exception as e:                               # offline, missing package: keep the fused order
                log.warning("reranker unavailable", model=n, error=f"{type(e).__name__}: {e}")
                return None
    return [float(s) for s in _model.rerank(query, texts)]
