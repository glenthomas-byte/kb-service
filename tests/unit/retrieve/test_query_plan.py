"""Phase 5 step 1: the question breakdown, validated against the user's own vocabulary (plan 5.2, D-017)."""
import pytest

from kb.retrieve import query_plan as qp
from kb.services import context, misc, review


def plan(**kw):
    return {"question": kw.pop("question", "q"), **kw}


@pytest.fixture
def schema(user, emb):
    context.set_embedder(emb)
    return context.ctx(user).schema


def test_types_relations_and_synonyms(schema):
    p, w = qp.normalize(plan(mentions=[{"text": "Acme", "type": "company"}, {"text": "Rex", "type": "pet"},
                                       {"text": "my", "type": None}],
                             ask={"what": "x", "relation": "employed_by", "target_type": "spaceship",
                                  "attribute": "Peanut Allergy"}), schema)
    assert [(m.text, m.type) for m in p.mentions] == [("Acme", "organization"), ("Rex", None), ("me", "person")]
    assert p.ask.relation == "works_at" and p.ask.target_type is None and p.ask.attribute == "peanut_allergy"
    assert {"mention 'Acme': type 'company' read as 'organization'", "mention 'Rex': unknown type 'pet' ignored",
            "relation 'employed_by' read as 'works_at'", "target_type: unknown type 'spaceship' ignored"} <= set(w)


def test_the_users_own_types_count(user, schema):
    sp = review.schema_propose(user, {"add_entity_type": {"name": "pet", "attributes": {}}})
    review.confirm(user, sp.proposal_id)
    p, w = qp.normalize(plan(mentions=[{"text": "Rex", "type": "pet"}]), context.ctx(user).schema)
    assert p.mentions[0].type == "pet" and w == []


def test_dates_limits_and_open_vocabularies(schema):
    p, w = qp.normalize(plan(question=" ", constraints={"time": {"from": "2026-09", "to": "2026-06"},
                                                        "message_time": {"from": "last week"},
                                                        "as_of": "June", "status": "maybe",
                                                        "sources": ["Slack", "slack", "Teams"], "domain": "Family"},
                             expansions=[f"w{i}" for i in range(14)] + ["w1"],
                             mentions=[{"text": f"m{i}"} for i in range(10)]), schema)
    c = p.constraints
    assert (c.time.start, c.time.end) == ("2026-06", "2026-09") and c.message_time is None
    assert c.as_of is None and c.status == "any" and c.sources == ["slack", "teams"] and c.domain == "family"
    assert len(p.expansions) == 10 and len(p.mentions) == 8
    assert any("swapped" in x for x in w) and any("no question text" in x for x in w)


def test_periods_count_a_fact_if_it_could_have_been_true():
    assert qp.could_overlap("2024-01", "2026-07", "2026-06-01", "2026-06-30")      # freight job in June
    assert not qp.could_overlap("2026-07", None, "2026-06-01", "2026-06-30")       # rail job starts in July
    assert qp.could_overlap("2026-07", None, "2026-07-31", "2026-07-31")           # partial month: whole month
    assert qp.could_overlap(None, None, "2020", "2020")


def test_examples_are_valid_and_query_schema_speaks_the_users_vocabulary(user, schema):
    for ex in qp.EXAMPLES:
        assert qp.normalize(ex, schema)[1] == [], ex["question"]
    out = misc.query_schema(user)
    assert "works_at" in out["link_types"] and "attributes" in out["link_types"]["works_at"]
    assert "unclassified" not in out["entity_types"] and out["domains"][:2] == ["personal", "business"]
    assert "retrieve" in out["how_to"] and out["synonyms"]["link_types"]["employed_by"] == "works_at"
