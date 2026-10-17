"""Phase 6 step 2: applying the owner's corrections (plan 6.3, D-032)."""
import pytest

from kb.content import disputed as disputed_mod
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.ids import uuid7
from kb.retrieve import answers
from kb.retrieve import retrieve as rmod
from kb.schema.models import Provenance, Status
from kb.services import context, review
from kb.services.errors import KbError
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent, link


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    msg = uuid7()                                                   # the message the Acme facts came from
    pv = lambda: [Provenance(source_id=msg, recorded_at=NOW, recorded_by="extract")]
    e = {"priya": ent("person", "Priya"), "acme": ent("organization", "Acme"), "dev": ent("person", "Dev"),
         "leo": ent("person", "Leo", free_attributes={"age": "4", "notes": "x"}), "maya": ent("person", "Maya"),
         "okafor": ent("person", "Sam Okafor"), "patel": ent("person", "Sam Patel")}
    ls = {"priya": link(e["priya"], "works_at", e["acme"], provenance=pv()),
          "dev": link(e["dev"], "works_at", e["acme"], provenance=pv()),
          "maya": link(e["dev"], "related_to", e["maya"], status=Status.proposed, attributes={"relation": "daughter"})}
    commit(cs(entities_upsert=list(e.values()), links_upsert=list(ls.values())), embedder=emb)
    return e, ls, msg


def node(user, i):
    return nodes.load_node(KnowledgePaths.for_user(user), i)


def fix(user, text, ops, **kw):
    return review.correct(user, text, changes={"operations": ops}, **kw)


def test_a_job_change(user, world):
    e, ls, _ = world
    out = fix(user, "Priya is at Globex now, not Acme — she moved in November.", [
        {"op": "end_fact", "link_id": ls["priya"].id, "ended": "2026-11"},
        {"op": "add_fact", "from": e["priya"].id, "type": "works_at", "to": {"name": "Globex", "type": "organization"},
         "valid_from": "2026-11"}], node_id=e["priya"].id)
    assert out.status == "applied" and out.ended_link_ids == [ls["priya"].id] and len(out.created_link_ids) == 1
    p = node(user, e["priya"].id)
    jobs = {(l.to_id == e["acme"].id, l.valid_from, l.valid_to) for l in p.links}
    assert (True, None, "2026-11") in jobs and (False, "2026-11", None) in jobs
    assert "Globex" in p.summary
    s = src_mod.load(ContentPaths.for_user(user), out.source_id)          # the owner's words are the source
    assert s.channel == "correction" and s.text.startswith("Priya is at Globex")
    new = next(l for l in p.links if l.valid_from == "2026-11")
    assert new.provenance[0].source_id == out.source_id and new.provenance[0].recorded_by == "correction"


def test_never_true_disputes_the_message_and_answers_say_so(user, world):
    e, ls, msg = world
    out = fix(user, "Dev never worked at Acme — I had that wrong.",
              [{"op": "retract_fact", "link_id": ls["dev"].id, "node_id": e["dev"].id}])
    assert out.withdrawn_link_ids == [ls["dev"].id] and out.disputed_source_ids == [msg]
    assert next(l for l in node(user, e["dev"].id).links if l.id == ls["dev"].id).status == Status.retracted
    m = rmod.retrieve(user, {"question": "Where does Priya work?", "mentions": [{"text": "Priya"}]})
    f = next(x for x in m.facts if "Acme" in x.text)
    assert f.from_disputed_message                                       # same message, other fact
    r = answers.record_answer(user, m.material_id, "Acme.", [f.id], 0.8)
    assert any("you corrected before" in c for c in r.caveats)
    review.undo_proposal(user, out.proposal_id)                          # undo: fact back, mark gone
    assert next(l for l in node(user, e["dev"].id).links if l.id == ls["dev"].id).status == Status.confirmed
    assert disputed_mod.sources(ContentPaths.for_user(user)) == set()


def test_details_claims_and_identity(user, world):
    e, ls, _ = world
    out = fix(user, "Leo is 5 now, the notes were junk; yes Maya is Dev's daughter; the Sams are different.", [
        {"op": "set_detail", "node_id": e["leo"].id, "key": "age", "value": "5"},
        {"op": "remove_detail", "node_id": e["leo"].id, "key": "notes"},
        {"op": "confirm_claim", "link_id": ls["maya"].id, "node_id": e["dev"].id},
        {"op": "not_same", "a": e["okafor"].id, "b": e["patel"].id}])
    leo = node(user, e["leo"].id)
    assert leo.free_attributes["age"] == "5" and "notes" not in leo.free_attributes
    assert [h["value"] for h in leo.free_attributes["_history"]["age"]] == ["4"]
    assert next(l for l in node(user, e["dev"].id).links if l.id == ls["maya"].id).status == Status.confirmed
    assert out.confirmed_claims == 1 and "recorded as different entries" in out.notes
    review.undo_proposal(user, out.proposal_id)
    leo = node(user, e["leo"].id)
    both = {**leo.free_attributes, **leo.attributes}
    assert both["age"] == "4" and both["notes"] == "x"
    assert next(l for l in node(user, e["dev"].id).links if l.id == ls["maya"].id).status == Status.proposed


def test_ask_owner_and_answer_only_change_nothing_and_bad_changes_are_refused(user, world):
    e, ls, _ = world
    q = fix(user, "Priya doesn't work at Acme.", [{"op": "ask_owner", "question": "Did she leave, or never?"}],
            node_id=e["priya"].id)
    assert q.status == "ask_owner" and q.question == "Did she leave, or never?" and q.proposal_id is None
    a = fix(user, "Your wording was odd.", [{"op": "answer_only", "why": "phrasing"}], node_id=e["priya"].id)
    assert a.status == "nothing_to_change"
    with pytest.raises(KbError, match="correction refused"):
        fix(user, "x", [{"op": "retract_fact", "link_id": ls["priya"].id}], node_id=e["dev"].id)
    with pytest.raises(KbError, match="do not fit the format"):
        fix(user, "x", [{"op": "teleport"}], node_id=e["dev"].id)
    assert len(node(user, e["priya"].id).links) == 1                     # nothing changed


def test_correct_over_rest(api, world):
    e, ls, _ = world
    r = api.post("/api/correct", json={"text": "Leo is 5.", "node_id": e["leo"].id, "changes": {"operations": [
        {"op": "set_detail", "node_id": e["leo"].id, "key": "age", "value": "5"}]}})
    assert r.status_code == 200, r.text and r.json()["status"] == "applied"
    assert api.get("/api/correction_schema").json()["examples"]


def test_wrong_dates_and_waiting_items_settled(user, world):
    e, ls, _ = world
    out = fix(user, "Dev started at Acme in July 2026.", [
        {"op": "fix_dates", "link_id": ls["dev"].id, "node_id": e["dev"].id, "valid_from": "2026-07"}])
    l = next(x for x in node(user, e["dev"].id).links if x.id == ls["dev"].id)
    assert l.valid_from == "2026-07" and "dates of" in out.changed_details[0]
    review.undo_proposal(user, out.proposal_id)
    assert next(x for x in node(user, e["dev"].id).links if x.id == ls["dev"].id).valid_from is None
    from kb.schema.models import Invalidation, Proposal
    held = Proposal(id=uuid7(), kind="extraction", source_ids=[], created_at=NOW, flags=["retraction"],
                    invalidations=[Invalidation(link_id=ls["dev"].id, action="retract", at=NOW, reason="x")])
    review.save_proposals(user, [held])
    out = fix(user, "Dev never worked at Acme.", [{"op": "retract_fact", "link_id": ls["dev"].id, "node_id": e["dev"].id}])
    assert review.load_proposal(context.ctx(user), held.id).status == "superseded"
    assert "settled" in " ".join(out.notes)


def test_correcting_an_answer_keeps_a_test_case_and_answers_again(user, world, emb):
    e, ls, _ = world
    plan = {"question": "Where does Priya work?", "mentions": [{"text": "Priya", "type": "person"}],
            "ask": {"what": "employer", "relation": "works_at"}, "constraints": {"status": "current"}}
    m = rmod.retrieve(user, plan)
    acme = next(f.id for f in m.facts if "Acme" in f.text)
    rec = answers.record_answer(user, m.material_id, "Priya works at Acme.", [acme], 0.9)
    out = review.correct(user, "She moved to Globex in November.", answer_id=rec.answer_id, changes={"operations": [
        {"op": "end_fact", "link_id": acme, "ended": "2026-11"},                      # no node_id: from the answer
        {"op": "add_fact", "from": e["priya"].id, "type": "works_at", "to": {"name": "Globex", "type": "organization"},
         "valid_from": "2026-11"}]})
    assert out.status == "applied" and out.test_case_id
    p = review.load_proposal(context.ctx(user), out.proposal_id)
    assert p.edits["text"] == "She moved to Globex in November." and p.edits["answer_id"] == rec.answer_id
    again = out.answer_again
    assert again["question"] == "Where does Priya work?"
    assert any("Globex" in f["text"] for f in again["facts"])                   # answer again from fresh material
    from kb.schema.models import TestCase
    from kb.store import files
    tc = files.read_json(KnowledgePaths.for_user(user).record_dir("tests") / f"{out.test_case_id}.json", TestCase)
    assert tc.kind == "correction" and tc.expected["answer"] == "Priya works at Acme."
    assert tc.expected["owner_said"].startswith("She moved") and tc.expected["operations"][0]["op"] == "end_fact"
    only = review.correct(user, "The facts are right, you just phrased it badly.", answer_id=rec.answer_id,
                          changes={"operations": [{"op": "answer_only", "why": "phrasing"}]})
    assert only.status == "nothing_to_change" and only.test_case_id and only.answer_again


def test_evaluation_fixes(user, world, emb):
    """Correction evaluation (Phase 6 step 5): ended-this-month, summaries with future ends, claims settled and
    carried over by merges, encounters of merged entries."""
    from kb import timeutil
    from kb.extract import review_split
    from kb.retrieve.gather import _ended
    from kb.schema.models import AttributeClaim, Proposal
    from tests.conftest import event
    today = timeutil.now_utc().date()
    this_month, next_year = today.strftime("%Y-%m"), str(today.year + 1)
    assert _ended(this_month, today.isoformat()) and not _ended(next_year, today.isoformat())
    e, ls, _ = world
    fix(user, "Priya leaves Acme next year.", [{"op": "end_fact", "link_id": ls["priya"].id, "node_id": e["priya"].id,
                                                "ended": next_year}])
    assert f"until {next_year}" in node(user, e["acme"].id).summary          # still there until then
    # a detail claim confirmed by the owner leaves the unconfirmed list
    leo = node(user, e["leo"].id).model_copy(update={"claims": {"school": [AttributeClaim(
        value="Lincoln", source_id=uuid7(), recorded_at=NOW)]}})
    commit(cs(entities_upsert=[leo]), embedder=emb)
    q = Proposal(id=uuid7(), kind="claim", source_ids=[], created_at=NOW, flags=["claim", "detail"],
                 target={"node_id": e["leo"].id, "attribute": "school", "value": "Lincoln"})
    review.save_proposals(user, [q])
    fix(user, "Yes, Leo goes to Lincoln.", [{"op": "confirm_claim", "node_id": e["leo"].id, "key": "school"}])
    assert review.unconfirmed(user).proposals == [] and node(user, e["leo"].id).free_attributes["school"] == "Lincoln"
    # merging moves claims and encounters along
    devin = ent("person", "Devin", claims={"notes": [AttributeClaim(value="game winner", source_id=uuid7(),
                                                                     recorded_at=NOW)]})
    me = ent("person", "Glen Thomas", aliases=["me"])
    commit(cs(entities_upsert=[devin, me], events_append=[event("2026-08-18", me, devin)]), embedder=emb)
    c2 = Proposal(id=uuid7(), kind="claim", source_ids=[], created_at=NOW, flags=["claim", "detail"],
                  target={"node_id": devin.id, "attribute": "notes", "value": "game winner"})
    review.save_proposals(user, [c2])
    fix(user, "Devin is Dev.", [{"op": "same", "keep": e["dev"].id, "drop": devin.id}])
    assert node(user, e["dev"].id).claims["notes"][0].value == "game winner"
    assert review.load_proposal(context.ctx(user), c2.id).target["node_id"] == e["dev"].id
    m = rmod.retrieve(user, {"question": "How do I know Dev?", "mentions": [{"text": "me"}, {"text": "Dev",
                                                                                            "type": "person"}]})
    assert "2026-08-18" in [x.occurred_on for x in m.encounters]
