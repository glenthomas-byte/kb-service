"""Knowledge manifest read/write and job records."""
from kb.schema.models import JobRecord, KnowledgeManifest
from kb.store import files
from kb.store.layout import KnowledgePaths

MAX_JOBS = 100


def load(kp: KnowledgePaths) -> KnowledgeManifest:
    return files.read_json(kp.manifest, KnowledgeManifest)


def save(kp: KnowledgePaths, m: KnowledgeManifest) -> None:
    files.write_json(kp.manifest, m)


def add_job(m: KnowledgeManifest, job: JobRecord) -> None:
    m.jobs = [*m.jobs, job][-MAX_JOBS:]
