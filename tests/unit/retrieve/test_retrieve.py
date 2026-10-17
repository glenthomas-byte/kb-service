"""Phase 5 step 5: retrieve end to end — material with citable ids, kept for checking (plan 5.6)."""
import os
import time
from datetime import timedelta

import pytest

from kb import timeutil
from kb.ingest.raw import RawItem
from kb.retrieve import retrieve as rmod
from kb.services import context
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store.commit import commit
from tests.conftest import cs, ent, link

PLAN = {"question": "Where does Dev work?", "mentions": [{"text": "Dev", "type": "employee"}],
        "ask": {"what": "employer", "relation": "works_at"}, "expansions": ["job"]}


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    dev, rail = ent("person", "Dev Patel", aliases=["Dev"]), ent("organization", "Rail Co")
    commit(cs(entities_upsert=[dev, rail], links_upsert=[link(dev, "works_at", rail, valid_from="2026-07")]),
           embedder=emb)
    ingest(user, [RawItem(text="Dev Patel started at Rail Co in July, loves the commute.")])
    return dev, rail


def test_material_has_citable_ids_and_is_kept(user, world):
    m = rmod.retrieve(user, PLAN)
    assert [f.text.split(" 2026")[0] for f in m.facts] == ["Dev Patel works_at Rail Co"]
    assert m.passages and m.passages[0].unprocessed
    assert m.citable() == {m.facts[0].id, *(p.id for p in m.passages)}
    assert "mention 'Dev': unknown type 'employee' ignored" in m.warnings
    assert rmod.load(user, m.material_id).citable() == m.citable()
    assert "record_answer" in m.how_to


def test_options_and_bad_plans(user, world):
    assert rmod.retrieve(user, PLAN, search_messages=False).passages == []
    assert rmod.retrieve(user, {**PLAN, "constraints": {"status": "ended"}}, wide=True).facts     # filters off
    with pytest.raises(KbError, match="names nothing"):
        rmod.retrieve(user, {"question": " "})
    with pytest.raises(KbError, match="does not fit"):
        rmod.retrieve(user, {"question": "x", "mentions": "Dev"})


def test_material_expires_after_seven_days(user, world):
    m = rmod.retrieve(user, PLAN)
    p = rmod._dir(user) / f"{m.material_id}.json"
    old = time.time() - 8 * 86400
    os.utime(p, (old, old))
    assert rmod.prune(user) == 1
    with pytest.raises(KbError, match="not found") as e:
        rmod.load(user, m.material_id)
    assert "kept for 7 days" in e.value.hint


def test_retrieve_over_rest(api, world):
    r = api.post("/api/retrieve", json={"plan": PLAN})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["facts"][0]["status"] == "confirmed" and j["material_id"] and j["resolved"][0]["matches"][0]["name"] == "Dev Patel"
    t = api.get("/api/traces", params={"limit": 5}).json()[0]
    assert t["kind"] == "retrieve"
