"""Phase 10 step 3: vocabulary changes applied properly — re-typing in place, widening a relation, renames, base
schema 1.3.0 (plan 10.2–10.3)."""
import pytest

from kb.schema import registry
from kb.services import context, review
from kb.store import feed as feed_mod
from kb.store import manifest as manifest_mod
from kb.store import names, nodes
from kb.store.commit import CommitValidationError, commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel"), "rex": ent("unclassified", "Rex", attributes={"suggested_type": "pet"}),
         "acme": ent("organization", "Acme")}
    ls = {"owns": link(e["dev"], "owns", e["rex"]), "works": link(e["dev"], "works_at", e["acme"])}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    return e, ls


def kp(user):
    return KnowledgePaths.for_user(user)


def node(user, eid):
    return nodes.load_node(kp(user), eid)


def _approve(user, change):
    out = review.schema_propose(user, change)
    return review.confirm(user, out.proposal_id)


def test_retype_in_place_moves_files_ids_names_links_and_counts(user, world, emb):
    e, ls = world
    _approve(user, {"add_entity_type": {"name": "pet", "attributes": {}}})          # re-types Rex on approval
    k = kp(user)
    rex = node(user, e["rex"].id)
    assert rex.type == "pet" and rex.id == e["rex"].id and "suggested_type" not in rex.attributes
    assert nodes.read_ids(k)[rex.id] == "pet"
    assert not k.node_path("unclassified", rex.id, False).exists() and k.node_path("pet", rex.id, False).exists()
    assert [n.type for n in names.lookup(k, "Rex")] == ["pet"]
    assert {l.to_type for l in node(user, e["dev"].id).links if l.type == "owns"} == {"pet"}   # the other end too
    assert {l.to_type for l in rex.links} == {"pet"}
    counts = manifest_mod.load(k).counts
    assert counts.get("pet") == 1 and "unclassified" not in counts
    assert any(f.op == "entity.retyped" and f.ids == {"entity": rex.id, "from": "unclassified", "to": "pet"}
               for f in feed_mod.read_feed(k.feed))


def test_retype_refused_when_a_fact_would_break(user, world, emb):
    e, _ = world
    with pytest.raises(CommitValidationError, match="breaks a fact"):          # works_at needs an organization end
        commit(cs(retype={e["acme"].id: "place"}), embedder=emb)
    assert node(user, e["acme"].id).type == "organization"


def test_widening_a_relation(user, world):
    e, _ = world
    _approve(user, {"add_entity_type": {"name": "pet", "attributes": {}}})
    with pytest.raises(Exception, match="already allows"):
        review.schema_propose(user, {"add_link_endpoint": {"link_type": "owns", "side": "to", "entity_type": "pet"}})
    _approve(user, {"add_link_endpoint": {"link_type": "related_to", "side": "to", "entity_type": "pet"}})
    s = context.ctx(user).schema
    assert "pet" in s.link_types["related_to"]["to"] and s.link_types["related_to"]["from"] == ["person"]
    commit(cs(links_upsert=[link(e["dev"], "related_to", node(user, e["rex"].id), attributes={"relation": "dog"})]),
           embedder=context.embedder())
    assert any(l.type == "related_to" for l in node(user, e["dev"].id).links)


def test_rejecting_a_widening_lets_the_waiting_fact_go(user, world):
    e, _ = world
    from tests.unit.extract.test_review_split import lk, m, run, waiting
    _approve(user, {"add_entity_type": {"name": "pet", "attributes": {}}})
    run(user, entities=[m(e["dev"].id, "Dev Patel"), m(e["rex"].id, "Rex", "pet")],
        links=[lk(e["dev"].id, "related_to", e["rex"].id, attributes={"relation": "dog"},
                hold="endpoint_not_allowed")])
    w = waiting(user)
    sp = next(q for q in w.values() if q.kind == "schema")
    assert sp.schema_change["add_link_endpoint"]["entity_type"] == "pet" and "extraction:waits_for_widening" in w
    review.reject(user, sp.id, "no")
    assert waiting(user) == {}


def test_rename_entity_type_link_type_and_attribute(user, world):
    e, _ = world
    _approve(user, {"add_entity_type": {"name": "pet", "attributes": {"breed": "string"}}})
    _approve(user, {"add_link_type": {"name": "walks", "from": ["person"], "to": ["pet"]}})
    rex = node(user, e["rex"].id)
    commit(cs(entities_upsert=[rex.model_copy(update={"attributes": {"breed": "lab"}, "links": []})],
              links_upsert=[link(e["dev"], "walks", rex)]), embedder=context.embedder())
    with pytest.raises(Exception, match="shared vocabulary"):
        review.schema_propose(user, {"rename": {"kind": "entity_type", "from": "person", "to": "human"}})
    r = _approve(user, {"rename": {"kind": "entity_type", "from": "pet", "to": "animal"}})
    assert node(user, rex.id).type == "animal"
    s = context.ctx(user).schema
    assert "pet" not in s.entity_types and registry.normalize_type("pet", s) == "animal"
    assert s.link_types["walks"]["to"] == ["animal"] and s.link_types["related_to"]["to"] == ["person"]
    _approve(user, {"rename": {"kind": "link_type", "from": "walks", "to": "takes_out"}})
    assert {l.type for l in node(user, rex.id).links} == {"owns", "takes_out"}
    assert {l.type for l in node(user, e["dev"].id).links} >= {"takes_out"}
    _approve(user, {"rename": {"kind": "attribute", "type": "animal", "from": "breed", "to": "kind_of_dog"}})
    assert node(user, rex.id).attributes == {"kind_of_dog": "lab"}
    v, _ = registry.validate_entity(rex.model_copy(update={"type": "animal", "attributes": {"breed": "poodle"}}),
                                    context.ctx(user).schema)
    assert v.attributes == {"kind_of_dog": "poodle"}                        # the old name still understood


def test_base_schema_1_3_relations():
    s = registry.merge(registry.load_base(), registry.Schema(version="0"))
    assert s.version == "1.4.0"                             # 1.4.0: contact details on a person (Phase 8)
    assert s.link_types["derived_from"]["from"] == ["table", "metric"]
    assert s.link_types["reads_from"]["to"] == ["table"] and s.link_types["writes_to"]["from"] == ["process", "step"]
    assert registry.normalize_type("defined_in", s, "link_types") == "defined_by"


def test_owner_relation_later_added_to_the_base_is_kept_as_a_widening():
    ext = registry.Schema.from_dict({"version": "1", "link_types": {"reads_from": {"from": ["person"], "to": ["table"]}}})
    s = registry.merge(registry.load_base(), ext)
    assert s.link_types["reads_from"]["from"] == ["process", "step", "person"]
