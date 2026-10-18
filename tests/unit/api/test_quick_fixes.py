"""Phase 11 step 3: the entry page's quick fixes (plan 11.2, D-037 item 2). Each case sends exactly what
web/src/lib/fixes.js builds — the owner's words from the button, the node, the operations — through REST `correct`;
each is applied and (merges excepted) undone again by undo_proposal."""
import pytest

from kb.schema.models import Status
from kb.services import context
from kb.store import events as events_mod
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent, event, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", free_attributes={"job": "logistics"}), "acme": ent("organization", "Acme"),
         "raj": ent("person", "Raj Mehta"), "devin": ent("person", "Devin")}
    ls = {"job": link(e["dev"], "works_at", e["acme"]),
          "claim": link(e["dev"], "knows", e["raj"], status=Status.proposed)}
    ev = event("2026-09-15", e["dev"], e["raj"], kind="meal")
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values()), events_append=[ev]), embedder=emb)
    return e, ls, ev


def _node(user, i):
    return nodes.load_node(KnowledgePaths.for_user(user), i)


def _link(user, e, lid):
    return next(l for l in _node(user, e.id).links if l.id == lid)


def _details(user, e):
    n = _node(user, e.id)
    return {**n.free_attributes, **n.attributes}


def _event(user, eid):
    kp = KnowledgePaths.for_user(user)
    return next(x for y in events_mod.years(kp) for x in events_mod.latest(events_mod.read_year(kp, y)) if x.id == eid)


def _fix(api, node_id, text, *ops):
    r = api.post("/api/correct", json={"text": text, "node_id": node_id, "changes": {"operations": list(ops)}})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["status"] == "applied", out
    return out


def _undo(api, out):
    assert api.post(f"/api/proposals/{out['proposal_id']}/undo").status_code == 200


def test_fact_fixes(api, user, world):
    e, ls, _ = world
    dev, job = e["dev"], ls["job"]
    out = _fix(api, dev.id, "Dev Patel works at Acme was never true",
               {"op": "retract_fact", "link_id": job.id, "node_id": dev.id})
    assert _link(user, dev, job.id).status == Status.retracted
    _undo(api, out)
    assert _link(user, dev, job.id).status == Status.confirmed

    out = _fix(api, dev.id, "Dev Patel works at Acme ended in 2026-09",
               {"op": "end_fact", "link_id": job.id, "node_id": dev.id, "ended": "2026-09"})
    assert _link(user, dev, job.id).valid_to == "2026-09"
    _undo(api, out)
    assert _link(user, dev, job.id).valid_to is None

    _fix(api, dev.id, "Dev Patel works at Acme: from 2024-01, still true",
         {"op": "fix_dates", "link_id": job.id, "node_id": dev.id, "valid_from": "2024-01", "valid_to": None})
    assert _link(user, dev, job.id).valid_from == "2024-01"

    _fix(api, dev.id, "Yes, Dev Patel knows Raj Mehta is right",
         {"op": "confirm_claim", "link_id": ls["claim"].id, "node_id": dev.id})
    assert _link(user, dev, ls["claim"].id).status == Status.confirmed


def test_detail_fixes(api, user, world):
    e, _, _ = world
    dev = e["dev"]
    out = _fix(api, dev.id, "Dev Patel's job is logistics manager",
               {"op": "set_detail", "node_id": dev.id, "key": "job", "value": "logistics manager"})
    assert _details(user, dev)["job"] == "logistics manager"
    _undo(api, out)
    assert _details(user, dev)["job"] == "logistics"
    _fix(api, dev.id, "Dev Patel has no job; that detail is wrong", {"op": "remove_detail", "node_id": dev.id, "key": "job"})
    assert "job" not in _details(user, dev)


def test_entry_and_event_fixes(api, user, world):
    e, _, ev = world
    dev = e["dev"]
    out = _fix(api, dev.id, "Dev Patel member of Tuesday league since 2025",
               {"op": "add_fact", "from": dev.id, "type": "member_of", "to": {"name": "Tuesday league", "type": "group"},
                "attributes": {}, "valid_from": "2025", "valid_to": None})
    [added] = [l for l in _node(user, dev.id).links if l.type == "member_of"]
    assert added.valid_from == "2025" and added.status == Status.confirmed
    _undo(api, out)
    assert _link(user, dev, added.id).status == Status.retracted          # withdrawn, kept in the history

    _fix(api, dev.id, "meal on 2026-09-15 was cancelled", {"op": "event_status", "event_id": ev.id, "status": "cancelled"})
    assert _event(user, ev.id).status == "cancelled"
    _fix(api, dev.id, "meal was on 2026-09-16, not 2026-09-15",
         {"op": "event_date", "event_id": ev.id, "occurred_on": "2026-09-16"})
    kp = KnowledgePaths.for_user(user)                       # the date fix writes the event again on its new day
    moved = [x for x in events_mod.read_year(kp, "2026") if set(x.participants) == set(ev.participants)]
    assert [x.occurred_on for x in moved] == ["2026-09-16"]

    _fix(api, dev.id, "Dev Patel and Raj Mehta are different", {"op": "not_same", "a": dev.id, "b": e["raj"].id})
    out = _fix(api, dev.id, "Dev Patel and Devin are the same", {"op": "same", "keep": dev.id, "drop": e["devin"].id})
    assert out["merged"] and "Devin" in _node(user, dev.id).aliases
    assert api.get(f"/api/nodes/{e['devin'].id}").json()["redirected_from"] == e["devin"].id
