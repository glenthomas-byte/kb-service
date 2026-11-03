"""Create a user: both areas (D-019), the knowledge git repository and the manifests (plan 1.3 init_user)."""
from kb import timeutil
from kb.content.store import init_content
from kb.embed.base import Embedder
from kb.schema import registry
from kb.schema.models import KnowledgeManifest
from kb.store import files, git
from kb.store.layout import KNOWLEDGE_GITIGNORE, KnowledgePaths, user_root


class UserExists(FileExistsError):
    pass


def init_user(user_id: str, *, embedder: Embedder) -> KnowledgeManifest:
    base = registry.load_base()
    merged = registry.merge(base, registry.Schema(version="0", base_version=base.version))
    m = KnowledgeManifest(user_id=user_id, created_at=timeutil.now_utc(), schema_version=merged.schema_version,
                          embedding_model=embedder.model_name, embedding_dimensions=embedder.dimensions)  # validates id
    kp = KnowledgePaths(user_root(user_id) / "knowledge")
    if kp.manifest.exists():
        raise UserExists(user_id)
    for d in (kp.entities, kp.events_root("encounter"), kp.events_root("run"), kp.indexes):
        d.mkdir(parents=True, exist_ok=True)
    for kind in ("proposals", "answers", "tests", "identity_links"):
        kp.record_dir(kind).mkdir(parents=True, exist_ok=True)
    files.write_json(kp.schema, {"base_version": base.version, "version": "0"})
    files.write_json(kp.manifest, m)
    kp.feed.mkdir(parents=True, exist_ok=True)
    init_content(user_id, embedder.model_name, embedder.dimensions)
    git.init(kp.root, KNOWLEDGE_GITIGNORE)
    return m
