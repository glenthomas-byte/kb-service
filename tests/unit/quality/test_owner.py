"""Phase 9 step 3: the owner's corrections become checks that are re-run (plan 9.5, D-035 item 5)."""
import pytest

from kb.jobs import registry
from kb.quality.owner import owner_checks
from kb.schema.models import TestCase
from kb.services import context, review
from kb.store import files, nodes
from kb.store.commit import commit
from tests.conftest import cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"priya": ent("person", "Priya Raman"), "acme": ent("organization", "Acme"),
         "claire": ent("person", "Claire", free_attributes={"birthday": "March 14"}),
         "dev": ent("person", "Dev"), "devin": ent("person", "Devin")}
    w = link(e["priya"], "works_at", e["acme"])
    commit(cs(entities_upsert=list(e.values()), links_upsert=[w]), embedder=emb)
    return e, w


def _cases(user):
    d = context.ctx(user).kp.record_dir("tests")
    return [files.read_json(p, TestCase) for p in d.glob("*.json")]


def test_corrections_write_checks_in_names_and_they_hold(user, world):
    e, w = world
    review.correct(user, "She's leaving Acme in November.", node_id=e["priya"].id,
                   changes={"operations": [{"op": "end_fact", "link_id": w.id, "ended": "2026-11"}]})
    review.correct(user, "Claire's birthday is March 15.", node_id=e["claire"].id,
                   changes={"operations": [{"op": "set_detail", "node_id": e["claire"].id, "key": "birthday",
                                            "value": "March 15"}]})
    review.correct(user, "Devin is Dev.", node_id=e["dev"].id,
                   changes={"operations": [{"op": "same", "keep": e["dev"].id, "drop": e["devin"].id}]})
    checks = sorted(str(t.checks) for t in _cases(user))
    assert checks == sorted(["{'facts': ['Priya Raman -works_at-> Acme | to 2026-11']}",
                             "{'details': ['Claire.birthday ~ March 15']}", "{'same': [['Dev', 'Devin']]}"])
    assert {t.domain for t in _cases(user)} == {"personal"}
    r = owner_checks(user)
    assert (r["corrections_with_checks"], r["checks"], r["holding"]) == (3, 3, 3)
    claire = nodes.load_node(context.ctx(user).kp, e["claire"].id)          # something changes it back
    commit(cs(entities_upsert=[claire.model_copy(update={"attributes": {}, "free_attributes": {"birthday": "March 14"},
                                                         "links": []})]), embedder=context.embedder())
    r = owner_checks(user)
    assert r["holding"] == 2 and r["failing"][0]["id"].endswith("detail · Claire.birthday ~ March 15")
    assert "2/3 checks" in registry.run(user, "owner_checks") and "Claire.birthday" in registry.run(user, "owner_checks")
