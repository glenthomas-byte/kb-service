"""Phase 9 step 3: checking expectations against memory, by names (plan 9.1, 9.4) — each kind passes and fails."""
from datetime import date

import pytest

from kb.ids import uuid7
from kb.quality import checks as ck
from kb.quality.expect import Checks
from kb.schema.models import Invalidation, Proposal, Status
from kb.services import context
from kb.store.commit import commit
from tests.conftest import NOW, cs, ent, event, link

AS_OF = date(2026, 10, 17)


@pytest.fixture
def snap(user, emb):
    context.set_embedder(emb)
    me = ent("person", "Glen Thomas", aliases=["me"])
    dev = ent("person", "Dev", attributes={"notes": "left-handed"}, free_attributes={"_history": {"x": "right"}})
    sam_o, sam_p = ent("person", "Sam Okafor"), ent("person", "Sam Patel")
    devin = ent("person", "Devin")
    lena = ent("person", "Lena", aliases=["Lena Park"])
    freight, rail = ent("organization", "a freight company"), ent("organization", "a rail company")
    austin = ent("place", "Austin")
    rule = ent("business_rule", "Order date rule", attributes={"statement": "Use the order date, not delivery."})
    ls = [link(dev, "works_at", freight, valid_to="2026-07"), link(dev, "works_at", rail, valid_from="2026-07"),
          link(dev, "lives_in", austin, status=Status.retracted), link(me, "knows", sam_o)]
    q = Proposal(id=uuid7(), kind="merge", source_ids=[], created_at=NOW, flags=["merge_candidate"],
                 target={"keep_id": dev.id, "drop_id": devin.id})
    commit(cs(entities_upsert=[me, dev, sam_o, sam_p, devin, lena, freight, rail, austin, rule], links_upsert=ls,
              proposals_update=[q], events_append=[event("2026-08-11", me, dev), event("2026-11-26", me, lena,
                                                                                          status="planned")]),
           embedder=emb)
    return ck.Snapshot.take(user, AS_OF)


def results(snap, **raw):
    return {r.kind + " " + r.id.split(" · ")[-1]: r.ok for r in ck.run(Checks.model_validate(raw), snap, "t")}


def test_entries_facts_and_their_status(snap):
    r = results(snap,
                entries=["person: Dev", "organization: ~rail", "person: Lena Park", "place: Paris"],
                no_entries=["*: ~Admin", "person: Devin"],
                facts=["Dev -works_at-> ~freight | ended, to 2026-07", "Dev -works_at-> ~rail | current, from 2026-07",
                       "Dev -*-> Austin | retracted", "Sam Okafor -knows-> me | either", "Sam Okafor -knows-> me",
                       "Dev -works_at-> ~freight | current"],
                no_facts=["Dev -*-> Austin | current", "Dev -works_at-> ~rail"])
    assert r == {"entry person: Dev": True, "entry organization: ~rail": True, "entry person: Lena Park": True,
                 "entry place: Paris": False, "no_entry *: ~Admin": True, "no_entry person: Devin": False,
                 "fact Dev -works_at-> ~freight | ended, to 2026-07": True,
                 "fact Dev -works_at-> ~rail | current, from 2026-07": True,
                 "fact Dev -*-> Austin | retracted": True, "fact Sam Okafor -knows-> me | either": True,
                 "fact Sam Okafor -knows-> me": False, "fact Dev -works_at-> ~freight | current": False,
                 "no_fact Dev -*-> Austin | current": True, "no_fact Dev -works_at-> ~rail": False}


def test_details_says_and_history_is_not_current(snap):
    r = results(snap, details=["Dev ~ left|lefty", "Dev ~ right"], no_details=["Dev ~ right", "Dev ~ left"],
                says=["business_rule: order date & delivery|fulfil", "business_rule: order date & refund"])
    assert r == {"detail Dev ~ left|lefty": True, "detail Dev ~ right": False, "no_detail Dev ~ right": True,
                 "no_detail Dev ~ left": False, "says business_rule: order date & delivery|fulfil": True,
                 "says business_rule: order date & refund": False}


def test_same_different_and_asked(snap):
    r = results(snap, same=[["Lena", "Lena Park"], ["Dev", "Devin"]], different=[["Sam Okafor", "Sam Patel"]],
                asks_same=[["Dev", "Devin"], ["Sam Okafor", "Sam Patel"]])
    assert r == {"same Lena = Lena Park": True, "same Dev = Devin": False, "different Sam Okafor ≠ Sam Patel": True,
                 "asks_same Dev ~ Devin": True, "asks_same Sam Okafor ~ Sam Patel": False}


def test_events_with_people_and_status(snap):
    r = results(snap, events=["2026-08-11 * with Dev", "2026-08 encounter with me, Dev | happened",
                              "2026-11 * with Lena | planned", "2026-11 * with Lena | happened", "2026-09 * with Dev"])
    assert r == {"event 2026-08-11 * with Dev": True, "event 2026-08 encounter with me, Dev | happened": True,
                 "event 2026-11 * with Lena | planned": True, "event 2026-11 * with Lena | happened": False,
                 "event 2026-09 * with Dev": False}


def test_a_merge_follows_to_the_kept_entry(user, emb, snap):
    from kb.services.review import merge
    dev, devin = next(iter(snap.resolve(ck.Name(text="Dev")))), next(iter(snap.resolve(ck.Name(text="Devin"))))
    merge(user, dev, devin, "same person")
    s2 = ck.Snapshot.take(user, AS_OF)
    r = results(s2, same=[["Dev", "Devin"]], asks_same=[["Dev", "Devin"]], facts=["Devin -works_at-> ~rail"])
    assert r == {"same Dev = Devin": True, "asks_same Dev ~ Devin": False, "fact Devin -works_at-> ~rail": True}


def test_waits_for_the_owner(user, emb, snap):
    lid = next(l.id for l in snap.links.values() if l.type == "works_at" and l.valid_from)
    q = Proposal(id=uuid7(), kind="extraction", source_ids=[], created_at=NOW, flags=["retraction"],
                 invalidations=[Invalidation(link_id=lid, action="retract", at="2026-10", reason="never true")])
    commit(cs(proposals_update=[q]), embedder=emb)
    r = results(ck.Snapshot.take(user, AS_OF), waits=["Dev -works_at-> ~rail", "Dev -*-> Austin",
                                                      "Dev -works_at-> ~freight"])
    assert r == {"waits Dev -works_at-> ~rail": True, "waits Dev -*-> Austin": True,      # asked · already withdrawn
                 "waits Dev -works_at-> ~freight": False}


def test_refinements_from_the_live_run(user, emb, snap):
    """Live run findings: a detail kept on a fact counts; any attribute may hold the text; a new entry given
    another's name as an alias does not make the two look merged."""
    dev = next(iter(snap.resolve(ck.Name(text="Dev"))))
    other = ent("person", "Devon", aliases=["Dev"])                       # an AI-given alias
    freight = next(i for i, e in snap.entities.items() if e.name == "a freight company")
    l = next(x for x in snap.links.values() if x.to_id == freight)
    commit(cs(entities_upsert=[other], links_upsert=[l.model_copy(update={"attributes": {"title": "logistics"}})]),
           embedder=emb)
    s2 = ck.Snapshot.take(user, AS_OF)
    r = results(s2, details=["Dev ~ logistics"], facts=["Dev -works_at-> ~freight | *~logist"],
                different=[["Dev", "Devon"]])
    assert r == {"detail Dev ~ logistics": True, "fact Dev -works_at-> ~freight | *~logist": True,
                 "different Dev ≠ Devon": True}
    assert s2.resolve_main(ck.Name(text="Dev")) == {dev}
