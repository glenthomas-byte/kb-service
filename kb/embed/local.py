"""Local embedder (D-024): fastembed, runs on CPU, no API key. Install with `pip install -e .[local-embed]`."""


class LocalEmbedder:
    _models: dict = {}

    def __init__(self, model_name: str = "BAAI/bge-small-en-v1.5"):
        self.model_name = model_name
        self.dimensions = 384 if "small" in model_name else 768

    def _model(self):
        if self.model_name not in self._models:
            from fastembed import TextEmbedding
            self._models[self.model_name] = TextEmbedding(self.model_name)
        return self._models[self.model_name]

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        return [v.tolist() for v in self._model().embed(texts, batch_size=64)]
