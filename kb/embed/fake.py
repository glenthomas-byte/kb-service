"""Deterministic embedder for tests and rebuild checks: sha256(text) → seeded RNG → unit vector."""
import hashlib

import numpy as np


class FakeEmbedder:
    def __init__(self, dimensions: int = 384, model_name: str = "fake-sha256"):
        self.dimensions = dimensions
        self.model_name = model_name

    def embed(self, texts: list[str]) -> list[list[float]]:
        out = []
        for t in texts:
            seed = int.from_bytes(hashlib.sha256(t.encode()).digest()[:8], "big")
            v = np.random.default_rng(seed).standard_normal(self.dimensions)
            out.append((v / np.linalg.norm(v)).astype(np.float32).tolist())
        return out
