"""Phase 4 step 2: the code checks on an extraction (plan 4.4), each with its prototype case."""
from datetime import date

import pytest

from kb.extract import checks, dates
from kb.schema import registry
from kb.schema.models import Invalidation, Proposal, ProposedEntity, ProposedEvent, ProposedLink, Resolution
from tests.conftest import NOW

DEV, THEO, LEAGUE, RAIL, ME = (f"01a14648-da2e-7255-9722-de4f676ef5{i}0" for i in range(5))
MEMBER, WORK = "01a14648-da2e-7255-9722-de4f676ef6a0", "01a14648-da2e-7255-9722-de4f676ef6b0"


@pytest.fixture
def schema():
    base = registry.load_base()
    return registry.MergedSchema(version=base.version, entity_types=base.entity_types, link_types=base.link_types,
                                 synonyms=base.synonyms)


def _input(text, channel="chat", author=None, ref="2026-10-16"):
    d = date.fromisoformat(ref)
    return {"source": {"id": "s", "channel": channel, "author": author, "text": text,
                       "reference_date": {"date": ref, "weekday": d.strftime("%A")}},
            "me": {"id": ME, "name": "Glen Thomas"},
            "candidates": [
                {"id": THEO, "type": "person", "name": "Theo Brooks", "aliases": ["Theo"], "facts": [
                    {"link_id": MEMBER, "from": "Theo Brooks", "type": "member_of",
                     "to": "Tuesday night basketball league"}]},
                {"id": DEV, "type": "person", "name": "Dev Patel", "aliases": ["Dev"], "facts": [
                    {"link_id": WORK, "from": "Dev Patel", "type": "works_at", "to": "Rail Company"}]},
                {"id": LEAGUE, "type": "group", "name": "Tuesday night basketball league", "aliases": [], "facts": []},
                {"id": RAIL, "type": "organization", "name": "Rail Company", "aliases": [], "facts": []}]}


def ent(ref, type_, name, decision="new", matched=None, **kw):
    return ProposedEntity(ref=ref, type=type_, name=name,
                          resolution=Resolution(decision=decision, matched_id=matched), **kw)


def lk(f, type_, t, evidence, conf=0.95, **kw):
    return ProposedLink(from_ref=f, type=type_, to_ref=t, evidence=evidence, confidence=conf, **kw)


def prop(**kw):
    return Proposal(id="01a14648-da2e-7255-9722-de4f676ef700", kind="extraction", source_ids=[], created_at=NOW, **kw)


def rules(p):
    return [(n.rule, n.action) for n in p.notes]


def test_evidence_must_be_a_quote(schema):
    text = "Dev's son Arjun starts\nat Lincoln Elementary next Monday."
    p = checks.run(prop(entities=[ent("n1", "person", "Arjun"), ent("n2", "organization", "Lincoln Elementary")],
                        links=[lk(DEV, "related_to", "n1", "DEV'S SON  ARJUN"),                  # case / spacing
                               lk("n1", "member_of", "n2", "Arjun starts at Lincoln Elementary"),  # across a line
                               lk(DEV, "works_at", RAIL, "Dev works at Rail Company")]),          # invented
                   _input(text), schema)
    assert [l.type for l in p.links] == ["related_to", "member_of"]
    assert ("evidence_not_in_message", "dropped") in rules(p)


def test_relative_dates_by_code(schema):
    text = "Dev starts at Rail Company next Monday."
    p = checks.run(prop(links=[lk(DEV, "works_at", RAIL, "Dev starts at Rail Company next Monday",
                                  valid_from="2026-10-18", when_text="next Monday")]), _input(text), schema)
    assert p.links[0].valid_from == "2026-10-19"                      # prototype: dated to a Sunday
    assert ("relative_date", "fixed") in rules(p)
    assert dates.resolve("in July", date(2026, 10, 16)) == "2027-07"
    assert dates.resolve("last Monday", date(2026, 10, 16)) == "2026-10-12"
    assert dates.resolve("on Friday", date(2026, 10, 16)) is None     # unknown: the AI's date is kept


def test_impossible_and_reversed_dates_are_removed(schema):
    text = "Dev worked at Rail Company."
    p = checks.run(prop(links=[lk(DEV, "works_at", RAIL, "Dev worked at Rail Company", valid_from="2026-02-30"),
                               lk(DEV, "works_at", RAIL, "Dev worked at Rail Company", valid_from="2026-05",
                                  valid_to="2025")]), _input(text), schema)
    assert [(l.valid_from, l.valid_to) for l in p.links] == [(None, None), (None, None)]
    assert rules(p) == [("bad_date", "fixed"), ("dates_reversed", "fixed")]


def test_types_synonyms_new_types_and_directions(schema):
    text = "Theo joined the Tuesday night basketball league. Dev founded Rail Company. Dev's dog Rex likes Theo."
    p = checks.run(prop(
        entities=[ent("n1", "pet", "Rex"), ent("n2", "company", "Acme")],
        links=[lk(LEAGUE, "member_of", THEO, "Theo joined the Tuesday night basketball league"),   # reversed
               lk(DEV, "founded", RAIL, "Dev founded Rail Company"),                               # unknown type
               lk("n1", "related_to", THEO, "Rex likes Theo"),                                    # unclassified ok
               lk(RAIL, "works_at", LEAGUE, "Dev founded Rail Company")]),                         # impossible
        _input(text), schema)
    by = {l.evidence: l for l in p.links}
    assert (by["Theo joined the Tuesday night basketball league"].from_ref, by[
        "Theo joined the Tuesday night basketball league"].to_ref) == (THEO, LEAGUE)
    assert by["Dev founded Rail Company"].hold == "new_link_type" and "new_link_type:founded" in p.flags
    rex = next(e for e in p.entities if e.ref == "n1")
    assert rex.type == "unclassified" and rex.attributes["suggested_type"] == "pet"
    assert "new_entity_type:pet" in p.flags
    assert [e.ref for e in p.entities] == ["n1"]                       # n2 (Acme) used by nothing: dropped
    assert {("direction", "fixed"), ("direction", "dropped"), ("new_link_type", "held"), ("new_entity_type", "held"),
            ("unused_entity", "dropped")} <= set(rules(p))


def test_one_end_not_allowed_waits_for_a_widening(schema):
    """Phase 10 (D-034 item 4): when only one end's kind is not allowed, the fact waits for the owner to widen the
    relation instead of being dropped; both ends wrong is still dropped."""
    text = "Dev knows the Tuesday night basketball league well."
    p = checks.run(prop(links=[lk(DEV, "knows", LEAGUE, "Dev knows the Tuesday night basketball league")]),
                   _input(text), schema)
    assert p.links[0].hold == "endpoint_not_allowed" and ("endpoint_not_allowed", "held") in rules(p)


def test_wrong_retraction_is_refused(schema):
    """Prototype error #1: 'Actually Theo moved from Dallas, not Austin' retracted Theo's league membership."""
    text = "Actually Theo moved from Dallas, not Austin. Dev left Rail Company in September."
    p = checks.run(prop(invalidations=[
        Invalidation(link_id=MEMBER, action="retract", at=NOW, reason="Actually Theo moved from Dallas, not Austin"),
        Invalidation(link_id=WORK, action="close", at="2026-09", reason="Dev left Rail Company in September")]),
        _input(text), schema)
    assert [i.link_id for i in p.invalidations] == [WORK]
    assert ("invalidation_unrelated", "dropped") in rules(p)
    ok = checks.run(prop(invalidations=[Invalidation(link_id=MEMBER, action="close", at="2026-10",
                                                     reason="Theo quit the league")]),
                    _input("Theo quit the league last week."), schema)
    assert len(ok.invalidations) == 1                                  # one end + words about membership


def test_hedged_and_uncertain_facts_become_claims(schema):
    text = "I think Dev works at Rail Company. Theo is in the Tuesday night basketball league."
    p = checks.run(prop(links=[lk(DEV, "works_at", RAIL, "Dev works at Rail Company", 0.9),
                               lk(THEO, "member_of", LEAGUE, "Theo is in the Tuesday night basketball league", 0.5),
                               lk(THEO, "member_of", LEAGUE, "Theo is in the Tuesday night basketball league", 0.95)]),
                   _input(text), schema)
    assert [(l.confidence, l.claim) for l in p.links] == [(0.69, True), (0.5, True), (0.95, False)]
    assert ("hedged", "fixed") in rules(p) and rules(p).count(("uncertain", "claim")) == 2


def test_encounters_include_the_user_in_their_own_notes(schema):
    text = "Had dinner with Dev yesterday."
    ev = ProposedEvent(occurred_on="2026-10-14", when_text="yesterday", participants=[DEV])
    p = checks.run(prop(proposed_events=[ev]), _input(text), schema)
    assert p.proposed_events[0].occurred_on == "2026-10-15" and p.proposed_events[0].participants == [ME, DEV]
    other = checks.run(prop(proposed_events=[ev]), _input(text, channel="slack", author={"name": "Ana"}), schema)
    assert other.proposed_events[0].participants == [DEV]               # someone else's message: unchanged


def test_reference_date_is_the_users_day_not_utc():
    from datetime import datetime, timezone
    from kb import timeutil
    evening_in_denver = datetime(2026, 10, 17, 1, 30, tzinfo=timezone.utc)          # Fri 16 Oct, 7:30 pm MDT
    assert timeutil.local_date(evening_in_denver, "America/Denver") == date(2026, 10, 16)
    assert timeutil.local_date(evening_in_denver, "Europe/London") == date(2026, 10, 17)


def test_details_need_a_quote_or_become_claims(schema):
    text = "Theo is a nurse. I think he is 34."
    theo = ent("t", "person", "Theo Brooks", decision="match", matched=THEO,
               attributes={"job": "nurse", "age": "34", "city": "Dallas"},
               attribute_evidence={"job": "Theo is a nurse", "age": "he is 34"})
    p = checks.run(prop(entities=[theo]), _input(text), schema)
    assert sorted(p.entities[0].claim_attributes) == ["age", "city"]       # hedged; no quote
    assert {(n.rule, n.action) for n in p.notes} == {("hedged", "claim"), ("detail_without_quote", "claim")}


def test_a_new_job_ends_the_old_one(schema):
    """Samples run, note 20: 'Priya's moving to Globex in November' never names Acme, but replaces the job."""
    text = "Priya is moving to Globex in November as head of procurement."
    PRIYA, ACME_JOB = "01a14648-da2e-7255-9722-de4f676ef5c0", "01a14648-da2e-7255-9722-de4f676ef6c0"
    inp = _input(text)
    inp["candidates"].append({"id": PRIYA, "type": "person", "name": "Priya Raman", "aliases": ["Priya"], "facts": [
        {"link_id": ACME_JOB, "from": "Priya Raman", "type": "works_at", "to": "Acme"}]})
    inv = Invalidation(link_id=ACME_JOB, action="close", at="2026-11", reason="Priya is moving to Globex in November")
    keep = checks.run(prop(entities=[ent("n1", "organization", "Globex")], invalidations=[inv],
                           links=[lk(PRIYA, "works_at", "n1", "Priya is moving to Globex")]), inp, schema)
    assert len(keep.invalidations) == 1 and ("replacement", "noted") in rules(keep)
    alone = checks.run(prop(invalidations=[inv]), inp, schema)            # no new job in the message: refused
    assert alone.invalidations == []

    # Acme is a candidate too, with the same fact on its card: the job is still Priya's to replace (live run)
    inp["candidates"].append({"id": "01a14648-da2e-7255-9722-de4f676ef5d0", "type": "organization", "name": "Acme",
                              "aliases": [], "facts": [{"link_id": ACME_JOB, "from": "Priya Raman", "type": "works_at",
                                                        "to": "Acme"}]})
    keep = checks.run(prop(entities=[ent("n1", "organization", "Globex")], invalidations=[inv],
                           links=[lk(PRIYA, "works_at", "n1", "Priya is moving to Globex")]), inp, schema)
    assert len(keep.invalidations) == 1


def test_typed_details_must_fit_their_type(schema):
    """Samples run 2, message 50: event.date '2025 (summer)' broke storing."""
    ev = ent("n1", "event", "Triple Bypass", attributes={"date": "2025 (summer)", "end_date": "soon"},
             attribute_evidence={"date": "the Triple Bypass", "end_date": "the Triple Bypass"})
    p = checks.run(prop(entities=[ev], links=[lk(THEO, "member_of", "n1", "rode the Triple Bypass")]),
                   _input("Theo rode the Triple Bypass last summer."), schema)
    assert p.entities[0].attributes == {"date": "2025"}
    assert ("bad_value", "fixed") in rules(p) and ("bad_value", "dropped") in rules(p)


def test_possessive_names_count_for_invalidations(schema):
    PRIYA, ACME_JOB = "01a14648-da2e-7255-9722-de4f676ef5c0", "01a14648-da2e-7255-9722-de4f676ef6c0"
    inp = _input("Priya's moving to Globex in November.")
    inp["candidates"].append({"id": PRIYA, "type": "person", "name": "Priya Raman", "aliases": ["Priya"], "facts": [
        {"link_id": ACME_JOB, "from": "Priya Raman", "type": "works_at", "to": "Acme"}]})
    p = checks.run(prop(entities=[ent("n1", "organization", "Globex")],
                        invalidations=[Invalidation(link_id=ACME_JOB, action="close", at="2026-11",
                                                    reason="Priya's moving to Globex in November.")],
                        links=[lk(PRIYA, "works_at", "n1", "Priya's moving to Globex")]), inp, schema)
    assert len(p.invalidations) == 1


def test_a_month_keeps_the_ais_year(schema):
    """Samples run 2: 'started at a rail company in July', said in September, was dated July 2027 by code."""
    text = "Dev started at Rail Company in July."
    inp = _input(text, ref="2026-09-10")
    p = checks.run(prop(links=[lk(DEV, "works_at", RAIL, "Dev started at Rail Company in July",
                                  valid_from="2026-07", when_text="in July")]), inp, schema)
    assert p.links[0].valid_from == "2026-07"
    q = checks.run(prop(links=[lk(DEV, "works_at", RAIL, "Dev started at Rail Company in July",
                                  valid_from=None, when_text="in July")]), inp, schema)
    assert q.links[0].valid_from == "2027-07"                          # no date from the AI: code's best guess


def test_a_rule_with_its_own_statement_is_kept_without_facts(schema):
    """Phase 9 live run: a rule whose only link was refused was dropped as unused, statement and all."""
    text = "Overlapping offer features are ordered arrays: each index is an overlapping offer group."
    p = checks.run(prop(entities=[
        ent("n1", "business_rule", "Overlapping offer array features",
            attributes={"statement": "Overlapping offer features are ordered arrays"}),
        ent("n2", "organization", "Acme")]), _input(text), schema)
    assert [e.ref for e in p.entities] == ["n1"]                       # the rule stays; a bare name does not


def test_a_table_explained_with_a_quoted_detail_is_kept_without_facts(schema):
    """D-036 item 5: business thread 01 explained a view only in a notes detail; it was dropped as unused."""
    text = "vw_reward_categories maps each reward to one category. Tom has notes on it too."
    q = "vw_reward_categories maps each reward to one category"
    p = checks.run(prop(entities=[
        ent("n1", "table", "main.foundational.vw_reward_categories", attributes={"notes": "one category per reward"},
            attribute_evidence={"notes": q}),
        ent("n2", "table", "main.other.vw_unquoted", attributes={"notes": "made up"}),       # no quote: a claim only
        ent("n3", "person", "Tom", attributes={"notes": "has notes"}, attribute_evidence={"notes": "Tom has notes"})]),
        _input(text), schema)
    assert [e.ref for e in p.entities] == ["n1"]                # a person with only a detail is still dropped


def test_people_not_named_are_not_stored(schema):
    """Consistency test 2026-11-10: 'unnamed woman ("she")' was a new entry each run. A described company stays."""
    text = "She works at Acme now. Dev joined a freight company."
    p = checks.run(prop(entities=[ent("n1", "person", 'unnamed woman ("she")'), ent("n2", "organization", "Acme"),
                                  ent("n3", "organization", "a freight company"), ent("n4", "person", "she")],
                        links=[lk("n1", "works_at", "n2", "She works at Acme now"),
                               lk(DEV, "works_at", "n3", "Dev joined a freight company"),
                               lk("n4", "knows", DEV, "She works at Acme now")]),
                   _input(text), schema)
    assert [e.name for e in p.entities] == ["a freight company"]                 # Acme: used by nothing now
    assert [(l.from_ref, l.to_ref) for l in p.links] == [(DEV, "n3")]
    assert rules(p).count(("placeholder", "dropped")) == 4                       # two people, two facts
    assert checks.placeholder("Unidentified man") and checks.placeholder("a colleague")
    assert not checks.placeholder("Sam Okafor") and not checks.placeholder("Someday Cafe")
