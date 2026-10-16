"""Per-user context shared by services: paths, manifest, schema, embedder (one per process)."""
from dataclasses import dataclass
from functools import cached_property

from kb.content.layout import ContentPaths
from kb.embed.base import get_embedder
from kb.schema import registry
from kb.services.errors import KbError
from kb.store import manifest as manifest_mod
from kb.store.layout import KnowledgePaths, user_root

_embedder = None


def embedder():
    global _embedder
    if _embedder is None:
        _embedder = get_embedder()
    return _embedder


def set_embedder(e) -> None:
    """Tests and the CLI choose the embedder (e.g. the fake one)."""
    global _embedder
    _embedder = e


@dataclass
class UserCtx:
    user_id: str

    @cached_property
    def kp(self) -> KnowledgePaths:
        return KnowledgePaths(user_root(self.user_id) / "knowledge")

    @cached_property
    def cp(self) -> ContentPaths:
        return ContentPaths(user_root(self.user_id) / "content")

    @property
    def manifest(self):
        return manifest_mod.load(self.kp)

    @cached_property
    def schema(self):
        return registry.load_merged(self.kp.root)

    @property
    def split(self) -> list[str]:
        return self.manifest.split_name_buckets


def ctx(user_id: str) -> UserCtx:
    c = UserCtx(user_id)
    if not c.kp.manifest.exists():
        raise KbError("not_found", f"user {user_id} does not exist", "create it with `kb init-user`")
    return c
