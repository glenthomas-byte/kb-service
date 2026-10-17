"""Phase 4 step 5: after storing — passages tagged, mentions extended, summaries, the sweep's extract tasks (4.7, 4.8)."""
import os
import time
from datetime import timedelta

import pytest

from kb import timeutil
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content.layout import ContentPaths
from kb.jobs.sweep import sweep
from kb.services import context, misc, review
from kb.services import tasks as task_svc
from kb.store import git, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.tasks import queue
from tests.conftest import cs, ent

TEXT = ("Weekly update from the family chat, lots of small news this week.\n" * 12 +
        "Dev's son Arjun Patel joined the Tuesday league this autumn.\n" + "More chatter about weekend plans.\n" * 10)


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "league": ent("group", "Tuesday league")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _extract(user, text, links, entities=()):
    out = misc.capture(user, text)
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "fact", "domain": "family",
                      "mentions": [], "priority": "normal", "reason": "x"}]}
    [x] = task_svc.submit_task(user, t.id, tri).follow_up_tasks
    task_svc.submit_task(user, x.id, {"entities": list(entities), "links": links, "invalidations": [], "events": [],
                                      "no_facts_reason": None})
    return out.source_id


def L(f, type_, t, evidence, conf=0.95, **attrs):
    return {"from_ref": f, "type": type_, "to_ref": t, "attributes": [{"key": k, "value": v} for k, v in attrs.items()],
            "valid_from": None, "valid_to": None, "when_text": None, "evidence": evidence, "confidence": conf}


ARJUN = {"ref": "n1", "existing_id": None, "type": "person", "name": "Arjun Patel", "aliases": ["Arjun"],
         "attributes": [], "possible_same_as": [], "same_as_reason": None}


def test_archived_passages_are_tagged_and_mentions_extended(user, world):
    e = world
    sid = _extract(user, TEXT, [L(e["dev"].id, "related_to", "n1", "Dev's son Arjun Patel", relation="son"),
                                L("n1", "member_of", e["league"].id, "Arjun Patel joined the Tuesday league")],
                   [ARJUN])
    cp = ContentPaths.for_user(user)
    s = src_mod.load(cp, sid)
    assert s.tier == "archive" and len(s.chunks) > 1
    arjun = next(m.entity_id for m in s.mentions if m.how == "extracted" and m.entity_id not in
                 (e["dev"].id, e["league"].id))
    tagged = [c for c in s.chunks if c.node_ids]
    assert len(tagged) == 1 and "Arjun Patel joined" in tagged[0].text
    assert set(tagged[0].node_ids) == {e["dev"].id, arjun, e["league"].id}
    assert [r["source_id"] for r in mentions_mod.sources(cp, arjun)] == [sid]           # who's in it
    hits = content_store.text_index(cp).search(None, entity_ids=[arjun], limit=50)       # word index knows too
    assert {h.chunk_id for h in hits} == {c.chunk_id for c in s.chunks}                # the message involves him


def test_summaries_follow_the_facts_in_the_same_commit(user, world):
    e = world
    _extract(user, "Dev's son Arjun Patel. I think Dev joined the Tuesday league.",
             [L(e["dev"].id, "related_to", "n1", "Dev's son Arjun Patel", relation="son"),
              L(e["dev"].id, "member_of", e["league"].id, "I think Dev joined the Tuesday league")], [ARJUN])
    kp = KnowledgePaths.for_user(user)
    dev = nodes.load_node(kp, e["dev"].id)
    assert dev.summary == "Person. son: Arjun Patel; member of Tuesday league (unconfirmed)."
    league = nodes.load_node(kp, e["league"].id)
    assert league.summary == "Group. Dev Patel member of this (unconfirmed)."
    [p] = [x for x in review._all_proposals(context.ctx(user)) if x.status == "auto_applied"]
    assert any(c["message"] == f"auto: {p.id}" for c in git.log(kp.root, 5))
    assert not any(c["message"].endswith("summaries") for c in git.log(kp.root, 10))   # no separate commit
    review.undo_proposal(user, p.id)
    assert nodes.load_node(kp, e["dev"].id).summary == "Person."


def test_sweep_gives_kept_messages_an_extract_task(user, world):
    out = misc.capture(user, "Dev joined the Tuesday league.")
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "fact", "domain": "family",
                      "mentions": [], "priority": "normal", "reason": "x"}]}
    [x] = task_svc.submit_task(user, t.id, tri).follow_up_tasks
    later = timeutil.now_utc() + timedelta(minutes=5)
    assert sweep(user, now=later).extract_tasks_created == 0         # it has one
    task_svc.release_task(user, x.id)
    tp = queue.TaskPaths.for_user(user)
    tp.open_path(x.id).unlink()                                      # the task is lost
    assert sweep(user, now=later).extract_tasks_created == 1
    assert sweep(user, now=later).extract_tasks_created == 0         # idempotent
    assert sweep(user).extract_tasks_created == 0                    # a just-staged message gets a grace period


def test_a_stuck_extraction_is_retried(user, world):
    """Samples run 2: storing crashed and left an open extraction; the message was never processed again."""
    from kb.ids import uuid7
    from kb.schema.models import Proposal
    out = misc.capture(user, "Dev joined the Tuesday league.")
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "fact", "domain": "family",
                      "mentions": [], "priority": "normal", "reason": "x"}]}
    [x] = task_svc.submit_task(user, t.id, tri).follow_up_tasks
    task_svc.release_task(user, x.id)
    queue.TaskPaths.for_user(user).open_path(x.id).unlink()           # the task is gone …
    left = Proposal(id=uuid7(), kind="extraction", source_ids=[out.source_id], created_at=timeutil.now_utc())
    review.save_proposals(user, [left])                                # … and a half-done extraction is left
    later = timeutil.now_utc() + timedelta(minutes=5)
    assert sweep(user, now=later).extract_tasks_created == 1
    assert review.load_proposal(context.ctx(user), left.id).status == "superseded"
