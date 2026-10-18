"""Phase 13 step 1 findings: the open-proposals index, and compaction (vectors and history)."""
import json
from datetime import timedelta

from kb.jobs.compact import compact
from kb.schema.models import Proposal
from kb.services import context, review
from kb.store import open_proposals
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent


def _p(status="open"):
    from kb.ids import uuid7
    return Proposal(id=uuid7(), kind="schema", status=status, created_at=NOW, source_ids=[],
                    schema_change={"add_entity_type": {"name": "boat", "attributes": {}}})


def test_open_proposals_are_kept_in_their_own_index(user, emb):
    context.set_embedder(emb)
    kp = KnowledgePaths.for_user(user)
    a, b, done = _p(), _p(), _p("rejected")
    review.save_proposals(user, [a, b, done])
    assert open_proposals.read(kp) == sorted([a.id, b.id])
    review.save_proposals(user, [a.model_copy(update={"status": "confirmed"})])
    assert open_proposals.read(kp) == [b.id]
    assert [p.id for p in review._open_proposals(review.ctx(user))] == [b.id]
    open_proposals.path(kp).unlink()                                # missing: built from the files again
    assert open_proposals.read(kp) == [b.id] and json.loads(open_proposals.path(kp).read_text()) == [b.id]


def test_compaction_shrinks_vectors_and_packs_the_history(user, emb):
    context.set_embedder(emb)
    for i in range(30):                                             # 30 commits, 30 vector writes
        commit(cs(user, entities_upsert=[ent("person", f"Person {i}")]), embedder=emb)
    r = compact(user, keep=timedelta(0))
    assert r["knowledge_tables"] >= 1 and r["git_gc"] == "ok" and r["after_bytes"] < r["before_bytes"]
    kp = KnowledgePaths.for_user(user)
    assert not any((kp.root / ".git" / "objects").glob("[0-9a-f][0-9a-f]/*"))   # no loose objects left
    from kb.services import read
    assert read.find(user, "Person 7").matches[0].name == "Person 7"           # still searchable
