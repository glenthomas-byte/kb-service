"""Phase 6 step 1: correction operations and their checks (plan 6.2)."""
import pytest

from kb.correct import changes as ch
from kb.schema.models import Status
from kb.services import context
from kb.store.commit import commit
from tests.conftest import cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"priya": ent("person", "Priya"), "acme": ent("organization", "Acme"), "dev": ent("person", "Dev"),
         "leo": ent("person", "Leo", attributes={"notes": "x"}, free_attributes={"age": "4"}),
         "okafor": ent("person", "Sam Okafor"), "patel": ent("person", "Sam Patel"),
         "league": ent("group", "Tuesday league")}
    ls = {"priya": link(e["priya"], "works_at", e["acme"]),
          "dev": link(e["dev"], "works_at", e["acme"], status=Status.proposed),
          "gone": link(e["dev"], "member_of", e["league"], status=Status.retracted)}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    return e, ls


def run(user, ops, node_id=None):
    return ch.check(user, ch.Changes.model_validate({"operations": ops}), node_id=node_id)


def test_a_valid_correction(user, world):
    e, ls = world
    r = run(user, [{"op": "end_fact", "link_id": ls["priya"].id, "ended": "2026-11"},
                   {"op": "add_fact", "from": e["priya"].id, "type": "employed_by",
                    "to": {"name": "Globex", "type": "company"}, "valid_from": "2026-11"},
                   {"op": "confirm_claim", "link_id": ls["dev"].id, "node_id": e["dev"].id},
                   {"op": "set_detail", "node_id": e["leo"].id, "key": "Age", "value": "5"},
                   {"op": "not_same", "a": e["okafor"].id, "b": e["patel"].id}], node_id=e["priya"].id)
    assert r.errors == []
    add = r.operations[1]
    assert add.type == "works_at" and add.to.type == "organization" and r.operations[3].key == "age"


def test_what_cannot_be_checked_is_refused(user, world):
    e, ls = world
    r = run(user, [{"op": "retract_fact", "link_id": ls["priya"].id},                       # no entry involved
                   {"op": "retract_fact", "link_id": ls["gone"].id, "node_id": e["dev"].id},  # already withdrawn
                   {"op": "end_fact", "link_id": ls["dev"].id, "node_id": e["dev"].id, "ended": "soon"},
                   {"op": "add_fact", "from": e["acme"].id, "type": "works_at", "to": e["league"].id},
                   {"op": "add_fact", "from": e["dev"].id, "type": "flies", "to": e["acme"].id},
                   {"op": "confirm_claim", "link_id": ls["priya"].id, "node_id": e["priya"].id},
                   {"op": "remove_detail", "node_id": e["leo"].id, "key": "shoe_size"},
                   {"op": "same", "keep": e["dev"].id, "drop": e["acme"].id},
                   {"op": "split", "node_id": e["dev"].id, "new_name": "Dev 2", "link_ids": [ls["priya"].id]},
                   {"op": "set_detail", "node_id": "01a14648-da2e-7255-9722-de4f676ef53f", "key": "x", "value": 1}])
    assert len(r.errors) == 10, r.errors
    assert "give node_id" in r.errors[0] and "already withdrawn" in r.errors[1]


def test_reversed_facts_are_turned_round_and_ask_owner_stands_alone(user, world):
    e, ls = world
    r = run(user, [{"op": "add_fact", "from": e["league"].id, "type": "member_of", "to": e["dev"].id}])
    assert r.errors == [] and r.operations[0].from_ == e["dev"].id and "reversed" in r.notes[0]
    q = run(user, [{"op": "ask_owner", "question": "Did Priya leave Acme, or was that never right?"}])
    assert q.ask_owner.startswith("Did Priya") and q.errors == []
    both = run(user, [{"op": "ask_owner", "question": "?"}, {"op": "retract_fact", "link_id": ls["priya"].id}])
    assert "only operation" in both.errors[0]


def test_correction_schema(user, world):
    s = ch.schema_for(user)
    assert "ask_owner" in s["how_to"] and len(s["examples"]) == 7 and "works_at" in s["link_types"]
    for ex in s["examples"]:
        ch.Changes.model_validate(ex["changes"])                     # every example fits the format
