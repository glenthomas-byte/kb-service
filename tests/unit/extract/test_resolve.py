"""Phase 4 step 3: resolution — exact, dotted names, close names → duplicate check task (plan 4.5)."""
import pytest

from kb.extract import resolve
from kb.services import context, misc, review
from kb.services import tasks as task_svc
from kb.services.errors import KbError
from kb.store import files, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.vectors import EntityVectors
from kb.schema.models import IdentityLink, Proposal, ProposedEntity, ProposedLink, Resolution
from tests.conftest import NOW, cs, ent


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"]), "devin": ent("person", "Devin Shah"),
         "arjun": ent("person", "Arjun Patel"),
         "tbl": ent("table", "main.foundational.vw_fact_reward_variants"),
         "short": ent("table", "agg_reward_metrics"),
         "rule": ent("business_rule", "Null model type", attributes={"statement": "model_type is null for SCM"}),
         "rail": ent("organization", "Rail Company")}
    commit(cs(entities_upsert=list(e.values())), embedder=emb)
    return e


def _p(*ents):
    return Proposal(id="01a14648-da2e-7255-9722-de4f676ef700", kind="extraction", source_ids=[], created_at=NOW,
                    entities=list(ents))


def pe(ref, type_, name, **kw):
    return ProposedEntity(ref=ref, type=type_, name=name, resolution=Resolution(decision="new"), **kw)


def test_exact_alias_and_dotted_names_match(user, world):
    e = world
    p, pairs = resolve.resolve(user, _p(pe("a", "person", "dev patel"), pe("b", "person", "Dev"),
                                        pe("c", "table", "vw_fact_reward_variants"),
                                        pe("d", "table", "main.metrics.agg_reward_metrics"),
                                        pe("f", "group", "Rail Company")))
    got = {x.ref: (x.resolution.decision, x.resolution.matched_id) for x in p.entities}
    assert got["a"] == ("match", e["dev"].id) and got["b"] == ("match", e["dev"].id)
    assert got["c"] == ("match", e["tbl"].id) and got["d"] == ("match", e["short"].id)    # dotted, both ways
    assert got["f"] == ("new", None)                                   # same name, different type
    assert pairs == [] and "awaiting_dedupe" not in p.flags
    assert {(n.item, n.rule) for n in p.notes} >= {("entity c", "dotted_name"), ("entity a", "exact_name")}


def test_close_names_need_a_duplicate_check(user, world, monkeypatch):
    e = world
    monkeypatch.setattr(EntityVectors, "search", lambda self, v, k=10, type_=None:
                        [("business_rule", e["rule"].id, 0.95)] if type_ == "business_rule" else [])
    p, pairs = resolve.resolve(user, _p(pe("a", "person", "Devi"), pe("b", "person", "Arjun"),
                                        pe("c", "business_rule", "SCM model type",
                                           attributes={"statement": "SCM rows have no model_type"})))
    got = {x["ref"]: x["candidate_id"] for x in pairs}
    assert got == {"a": e["devin"].id, "b": e["arjun"].id, "c": e["rule"].id}
    assert "awaiting_dedupe" in p.flags and all(x.resolution.decision == "new" for x in p.entities)


def _extract_with(user, world, text, entity):
    """capture → triage → extract task; submit an extraction proposing `entity` as new; returns the follow-ups."""
    out = misc.capture(user, text)
    t = out.tasks[0]
    tri = {"items": [{"source_id": out.source_id, "relevant": True, "kind": "fact", "domain": "personal",
                      "mentions": [], "priority": "normal", "reason": "x"}]}
    [x] = task_svc.submit_task(user, t.id, tri).follow_up_tasks
    league = {"ref": "n2", "existing_id": None, "type": "group", "name": "Thursday chess club", "aliases": [],
              "attributes": [], "possible_same_as": [], "same_as_reason": None}
    res = {"entities": [{"ref": "n1", "existing_id": None, "aliases": [], "attributes": [], "possible_same_as": [],
                         "same_as_reason": None, **entity}, league],
           "links": [{"from_ref": "n1", "type": "member_of", "to_ref": "n2", "attributes": [], "valid_from": None,
                      "valid_to": None, "when_text": None, "evidence": text.rstrip("."), "confidence": 0.95}],
           "invalidations": [], "events": [], "no_facts_reason": None}
    return task_svc.submit_task(user, x.id, res)


@pytest.mark.parametrize("verdict, confidence, expect", [
    ("same", 0.99, "match"), ("same", 0.8, "suspected"), ("unsure", 0.5, "suspected"), ("different", 0.9, "different")])
def test_duplicate_check_verdicts(user, world, verdict, confidence, expect):
    e = world
    r = _extract_with(user, world, "Devi joined the Thursday chess club.", {"type": "person", "name": "Devi"})
    [d] = r.follow_up_tasks
    assert d.kind == "dedupe" and d.input["pairs"][0]["known"]["name"] == "Devin Shah"
    [p] = review.pending(user).proposals
    with pytest.raises(KbError, match="duplicate check"):
        review.confirm(user, p.id)                                     # waits for the check
    with pytest.raises(KbError, match="exactly one verdict"):
        task_svc.submit_task(user, d.id, {"verdicts": [
            {"pair_id": "n1|x", "verdict": "same", "confidence": 1, "reason": "x"}]})
    task_svc.submit_task(user, d.id, {"verdicts": [{"pair_id": d.input["pairs"][0]["pair_id"], "verdict": verdict,
                                                    "confidence": confidence, "reason": "both play chess"}]})
    out = review.confirm(user, p.id)
    kp = KnowledgePaths.for_user(user)
    links = [files.read_json(x, IdentityLink) for x in kp.record_dir("identity_links").glob("*.json")]
    if expect == "match":
        assert out.created_entity_ids and nodes.load_node(kp, e["devin"].id).aliases == ["Devi"]
        assert not links
    else:
        new = next(i for i in out.created_entity_ids if nodes.load_node(kp, i).name == "Devi")
        [il] = links
        assert (il.a_id, il.b_id) == (new, e["devin"].id)
        assert (il.relation, il.status) == (("same_as", "suspected") if expect == "suspected"
                                            else ("not_same_as", "confirmed"))


def test_dotted_names_match_even_when_the_ai_was_unsure(user, world):
    e = world
    doubt = pe("a", "table", "foundational.vw_fact_reward_variants")
    doubt.resolution.candidates = [(e["tbl"].id, 0.0)]
    p, pairs = resolve.resolve(user, _p(doubt))
    assert (p.entities[0].resolution.decision, p.entities[0].resolution.matched_id) == ("match", e["tbl"].id)
    assert pairs == []


def test_names_without_the_or_a_note_in_brackets_match(user, emb):
    """Consistency test 2026-11-10: 'the running club' / 'running club', 'combine step (incrementality workflow)' /
    'combine step' were the same thing named two ways."""
    from kb.store import names
    from kb.services.context import ctx
    context.set_embedder(emb)
    club, step = ent("group", "The Running Club"), ent("step", "Combine step")
    commit(cs(entities_upsert=[club, step]), embedder=emb)
    p, pairs = resolve.resolve(user, _p(pe("a", "group", "Running Club"),
                                        pe("b", "step", "combine step (incrementality workflow)"),
                                        pe("c", "group", "the running club")))
    got = {x.ref: (x.resolution.decision, x.resolution.matched_id) for x in p.entities}
    assert got == {"a": ("match", club.id), "b": ("match", step.id), "c": ("match", club.id)}
    assert ("entity a", "name_variant") in {(n.item, n.rule) for n in p.notes}
    assert names.variants("The Running Club (Boulder)") == ["the running club", "running club (boulder)",
                                                            "running club"]
    assert names.find_by_name(ctx(user).kp, "running club")[0][1:] == (95, "variant")
    assert names.variants("a freight company (Dev's employer)") == []          # a description: no short form
