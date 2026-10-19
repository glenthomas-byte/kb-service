"""Local embedder (D-024): fastembed, runs on CPU, no API key. Install with `pip install -e .[local-embed]`."""


import threading
from collections import OrderedDict

LONG_CHARS = 1000                   # ~250 tokens: longer texts are embedded 8 at a time (Phase 13 finding: 64 long
                                    # pages at once took the model's working memory to over 2 GB)
CACHE_MAX = 4096                    # recent texts (≈ 6 MB): a message is embedded once on arrival, not three times


class LocalEmbedder:
    _models: dict = {}
    _cache: OrderedDict = OrderedDict()                # (model, text) → vector, most recently used last
    _lock = threading.Lock()

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5"):
        self.model_name = model_name
        self.dimensions = 384 if "small" in model_name else 768

    def _model(self):
        if self.model_name not in self._models:
            from fastembed import TextEmbedding
            self._models[self.model_name] = TextEmbedding(self.model_name)
        return self._models[self.model_name]

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Texts embedded recently come from a small cache (Phase 13 finding: arriving messages were embedded for
        the recent table, their passages and the sorting task — the same text three times)."""
        if not texts:
            return []
        with self._lock:
            hit = {t: self._cache.get((self.model_name, t)) for t in texts}
        todo = list(dict.fromkeys(t for t, v in hit.items() if v is None))
        for part, size in (([t for t in todo if len(t) <= LONG_CHARS], 64), ([t for t in todo if len(t) > LONG_CHARS], 8)):
            if part:                    # long texts in small batches: same vectors, a fraction of the memory
                for t, v in zip(part, self._model().embed(part, batch_size=size)):
                    hit[t] = v.tolist()
        with self._lock:
            for t in texts:
                self._cache[(self.model_name, t)] = hit[t]
                self._cache.move_to_end((self.model_name, t))
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
        return [list(hit[t]) for t in texts]
