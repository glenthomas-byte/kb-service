"""Phase 5 step 2: who or what a question means (plan 5.3)."""
import pytest

from kb import timeutil
from kb.ids import uuid7
from kb.retrieve import query_plan as qp
from kb.retrieve.resolve import resolve
from kb.schema.models import IdentityLink
from kb.services import context, review
from kb.store.commit import commit
from tests.conftest import cs, ent


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "okafor": ent("person", "Sam Okafor", aliases=["Sam"]),
         "patel": ent("person", "Sam Patel"), "dev": ent("person", "Dev"), "devin": ent("person", "Devin"),
         "rail_org": ent("organization", "Rail Company"), "rail_grp": ent("group", "Rail Company"),
         "tbl": ent("table", "main.foundational.vw_fact_reward_variants"), "devon": ent("person", "Devon Price")}
    il = IdentityLink(id=uuid7(), a_id=e["devin"].id, b_id=e["dev"].id, relation="same_as", confidence=0.85,
                      status="suspected", reason="same league", created_at=timeutil.now_utc())
    commit(cs(entities_upsert=list(e.values()), identity_links_upsert=[il]), embedder=emb)
    return e


def ask(user, *mentions, wide=False):
    p, _ = qp.normalize({"question": "q", "mentions": [{"text": t, "type": ty} for t, ty in mentions]},
                        context.ctx(user).schema)
    return resolve(user, p, wide=wide)


def names_of(r):
    return [(m.name, m.method) for m in r.matches]


def test_me_first_names_and_ambiguity(user, world):
    me, sam = ask(user, ("I", None), ("Sam", "person"))
    assert names_of(me) == [("Glen Thomas", "me")]
    assert {m.name for m in sam.matches} == {"Sam Okafor", "Sam Patel"} and sam.ambiguous
    assert "2 different entries" in sam.note


def test_clear_matches_win_and_duplicates_come_along(user, world):
    [dev] = ask(user, ("Dev", "person"))
    assert names_of(dev) == [("Dev", "exact"), ("Devin", "possibly_same")] and not dev.ambiguous
    assert dev.matches[1].possibly_same_as == world["dev"].id
    [wide] = ask(user, ("Dev", "person"), wide=True)
    assert {"Devon Price"} <= {m.name for m in wide.matches}               # the second pass keeps vague ones


def test_types_dotted_names_and_nothing(user, world):
    org, tbl, none = ask(user, ("Rail Company", "organization"), ("vw_fact_reward_variants", None),
                         ("Zanzibar", None))
    assert names_of(org) == [("Rail Company", "exact")] and org.matches[0].type == "organization"
    assert names_of(tbl) == [("main.foundational.vw_fact_reward_variants", "segment")]
    assert none.matches == [] and "nothing in memory" in none.note
    [both] = ask(user, ("Rail Company", None))                             # no type given: both, ambiguous
    assert {m.type for m in both.matches} == {"organization", "group"} and both.ambiguous


def test_merged_names_still_find_the_kept_entry(user, world):
    review.merge(user, world["dev"].id, world["devin"].id, "same person")
    [r] = ask(user, ("Devin", "person"))
    assert names_of(r)[0] == ("Dev", "alias")


def test_loose_matches_are_not_ambiguous(user, world):
    """Evaluation B8: a table not in memory matched 5 unrelated tables loosely and was called ambiguous."""
    [r] = ask(user, ("vw_fact_reward_variant", "table"))           # near-spelling only
    assert r.matches and not r.ambiguous and all(not m.clear for m in r.matches)
    assert "loose matches" in r.note and "nothing in memory is called" in r.note
