"""Phase 14 (plan A.14, D-043): common world knowledge applied when a question is asked — chains, family, type
hierarchy, expectations — given as inferred facts (never stored), cited with a caveat, switchable per user."""
import pytest

from kb.retrieve import query_plan as qp
from kb.retrieve.gather import gather
from kb.retrieve.resolve import resolve
from kb.schema import priors, registry
from kb.services import context
from kb.store import nodes
from kb.store.commit import CommitValidationError, commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "dev": ent("person", "Dev Patel"),
         "ana": ent("person", "Ana Patel"), "leo": ent("person", "Leo Patel"), "raj": ent("person", "Raj Patel"),
         "boulder": ent("place", "Boulder"), "colorado": ent("place", "Colorado"), "usa": ent("place", "USA"),
         "team": ent("group", "Data team"), "acme": ent("organization", "Acme"), "rail": ent("organization", "Rail Co")}
    ls = [link(e["dev"], "lives_in", e["boulder"]), link(e["boulder"], "located_in", e["colorado"]),
          link(e["colorado"], "located_in", e["usa"]),
          link(e["dev"], "related_to", e["ana"], attributes={"relation": "sister"}),      # Ana is Dev's sister
          link(e["ana"], "related_to", e["leo"], attributes={"relation": "son"}),         # Leo is Ana's son
          link(e["raj"], "related_to", e["dev"], attributes={"relation": "son"}),         # Dev is Raj's son
          link(e["dev"], "member_of", e["team"]), link(e["team"], "part_of", e["acme"]),
          link(e["dev"], "works_at", e["acme"]), link(e["dev"], "works_at", e["rail"])]
    commit(cs(entities_upsert=list(e.values()), links_upsert=ls), embedder=emb)
    return e


def run(user, **raw):
    p, _ = qp.normalize({"question": "q", **raw}, context.ctx(user).schema)
    return gather(user, p, resolve(user, p))


DEV = [{"text": "Dev Patel", "type": "person"}]


def _inferred(g):
    return {f.text.split(" [")[0]: f for f in g.facts if f.status == "inferred"}


def test_chains(user, world):
    g = run(user, mentions=DEV, ask={"what": "where he lives", "relation": "lives_in"})
    inf = _inferred(g)
    assert set(inf) == {"Dev Patel lives_in Colorado", "Dev Patel lives_in USA"}
    usa = inf["Dev Patel lives_in USA"]
    assert len(usa.inferred_from) == 3 and usa.rule == "chain:lives_in"
    assert "through Colorado" in usa.text
    assert all(f.status == "confirmed" for f in g.facts if f.type == "lives_in" and f.to_id == world["boulder"].id)


def test_family_both_ways_and_through_one_person(user, world):
    g = run(user, mentions=DEV, ask={"what": "family", "relation": "related_to"})
    inf = _inferred(g)
    assert "Dev Patel related_to Leo Patel (relation: nephew)" in inf           # sister's son
    assert "Dev Patel related_to Raj Patel (relation: parent)" in inf           # stated from Raj's side
    assert "through Ana Patel" in inf["Dev Patel related_to Leo Patel (relation: nephew)"].text


def test_expectation_note_and_membership_chain(user, world):
    g = run(user, mentions=DEV, ask={"what": "anything"})
    assert any("usually has one current employer; 2 are recorded" in n for n in g.notes)
    assert "Dev Patel member_of Acme" in _inferred(g)


def test_never_stored(user, world):
    run(user, mentions=DEV, ask={"what": "where he lives", "relation": "lives_in"})
    dev = nodes.load_node(KnowledgePaths.for_user(user), world["dev"].id)
    assert {l.to_id for l in dev.links if l.type == "lives_in"} == {world["boulder"].id}


def test_switch_off(user, world):
    rows = {r["id"]: r for r in priors.set_on(user, "chain:lives_in", False)}
    assert rows["chain:lives_in"]["on"] is False and rows["family"]["on"] is True
    g = run(user, mentions=DEV, ask={"what": "where he lives", "relation": "lives_in"})
    assert not _inferred(g)
    priors.set_on(user, "chain:lives_in", True)
    assert _inferred(run(user, mentions=DEV, ask={"what": "where", "relation": "lives_in"}))
    with pytest.raises(Exception):
        priors.set_on(user, "no-such-prior", False)


def test_cited_inferred_fact_has_a_caveat(api, user, world):
    plan = {"question": "Where does Dev live?", "mentions": DEV, "ask": {"what": "home", "relation": "lives_in"},
            "constraints": {}, "answer_shape": "value"}
    m = api.post("/api/retrieve", json={"plan": plan}).json()
    usa = next(f for f in m["facts"] if f["status"] == "inferred" and "USA" in f["text"])
    out = api.post("/api/answers", json={"material_id": m["material_id"], "answer": "In the USA (Boulder).",
                                         "cited": [usa["id"]], "confidence": 0.8}).json()
    assert any(c.startswith("inferred") for c in out["caveats"])
    assert api.get("/api/priors").json()["priors"][0]["id"] == "types"


def test_type_hierarchy(user, emb):
    ext = {"version": "1", "entity_types": {"school": {"attributes": {}}}}
    kp = KnowledgePaths.for_user(user)
    from kb.store import files
    files.write_json(kp.schema, {**files.read_json(kp.schema), **ext})
    context.ctx(user).__dict__.pop("schema", None)
    s = registry.load_merged(kp.root)
    assert registry.ancestors("school", s) == ["organization"]
    kid, school = ent("person", "Mia"), ent("school", "Lincoln Elementary")
    commit(cs(entities_upsert=[kid, school], links_upsert=[link(kid, "member_of", school)]), embedder=emb)
    priors.set_on(user, "types", False)
    with pytest.raises(CommitValidationError):
        commit(cs(entities_upsert=[ent("person", "Ben"), s2 := ent("school", "Oak High")],
                  links_upsert=[link(ent("person", "Ben"), "works_at", s2)]), embedder=emb)
