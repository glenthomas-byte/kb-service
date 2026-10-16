"""Embedder interface (plan 1.9)."""
from typing import Protocol


class Embedder(Protocol):
    model_name: str
    dimensions: int

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class EmbeddingModelMismatch(RuntimeError):
    """The stored vectors were made with a different model or dimension. Resolve with `kb rebuild`."""


def check(manifest, embedder) -> None:
    """The embedder must match the model recorded in the area's manifest (plan 1.8)."""
    if (manifest.embedding_model, manifest.embedding_dimensions) != (embedder.model_name, embedder.dimensions):
        raise EmbeddingModelMismatch(
            f"this area's vectors use {manifest.embedding_model}/{manifest.embedding_dimensions}, not "
            f"{embedder.model_name}/{embedder.dimensions}; run `kb rebuild` to switch models")


def get_embedder(provider: str | None = None):
    from kb import config
    provider = provider or config.get("embedding", "provider", default="local")
    if provider == "fake":
        from kb.embed.fake import FakeEmbedder
        return FakeEmbedder(int(config.get("embedding", "dimensions", default=384)))
    if provider == "local":
        from kb.embed.local import LocalEmbedder
        return LocalEmbedder(config.get("embedding", "model", default="BAAI/bge-small-en-v1.5"))
    raise ValueError(f"unknown embedding provider {provider!r}")
