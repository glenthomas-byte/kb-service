"""D-059: never-store rules. A message matching one of the owner's rules is dropped at the doorway, after its context
is known and before anything is saved; only a count per rule is kept. Rules sit at a level: everywhere, a wall
(with its compartments) or a compartment alone, and the level is never guessed."""
import pytest

from kb.ingest.raw import RawItem
from kb.schema.models import Participant
from kb.services import context
from kb.services import contexts as svc
from kb.services import never_store as ns
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.services.store import store
from tests.unit.ingest.test_scrub import _everything_on_disk

ACME = "email:me@acme.test"
GMAIL = "email:me@gmail.test"


@pytest.fixture
def world(user, emb):
    """Personal (Gmail, with a private Health compartment) and Acme (work email)."""
    context.set_embedder(emb)
    svc.change_context(user, None, new=True, name="Acme", accounts=[ACME])
    svc.change_context(user, "personal", accounts=[GMAIL])
    svc.change_context(user, None, new=True, name="Health", parent="personal", private=True)
    return user


def _note(text, account=None, context_=None, **kw):
    return RawItem(channel="email", text=text, account=account, context=context_, **kw)


def _stored(out):
    return [i.source_id for i in out.items if i.source_id]


def test_a_rule_needs_a_level_and_a_condition(world):
    for level in (None, "", "  "):
        with pytest.raises(KbError) as e:
            ns.add_rule(world, "HR", level, {"text": ["disciplinary"]})
        assert e.value.code == "validation" and "everywhere" in e.value.hint     # never guessed: the choices
    with pytest.raises(KbError):
        ns.add_rule(world, "HR", "nowhere", {"text": ["disciplinary"]})
    with pytest.raises(KbError):
        ns.add_rule(world, "HR", "acme", {"text": ["  "]})
    with pytest.raises(KbError):
        ns.add_rule(world, "HR", "acme", {"colour": ["red"]})
    out = ns.add_rule(world, "HR", "acme", {"text": "disciplinary"})
    assert [(r.name, r.level, r.level_label) for r in out.rules] == [("HR", "acme", "Acme")]
    assert [x["id"] for x in out.levels] == ["everywhere", "personal", "health", "acme"]


def test_levels_follow_the_hierarchy(world):
    ns.add_rule(world, "Work HR", "acme", {"text": ["disciplinary"]})
    ns.add_rule(world, "Doctor", "health", {"from": ["dr@clinic.test"]})
    ns.add_rule(world, "Diagnosis", "everywhere", {"text": ["my diagnosis"]})
    out = ingest(world, [
        _note("Acme: disciplinary meeting on Monday", ACME),                     # wall rule: dropped
        _note("Personal: a disciplinary board game night", GMAIL),               # not the wall's rule
        _note("From the doctor", "email:me@gmail.test", "health",
              author=Participant(name="Dr Ray", email="dr@clinic.test")),        # the compartment's own rule
        _note("From the doctor again", GMAIL, author=Participant(email="dr@clinic.test")),   # Personal: not there
        _note("Acme: about my diagnosis, I'm out Friday", ACME),                 # everywhere
        _note("Gmail: my diagnosis came back fine", GMAIL)])                     # everywhere
    assert [i.not_stored_by for i in out.items] == ["Work HR", None, "Doctor", None, "Diagnosis", "Diagnosis"]
    assert out.stored == 2 and out.not_stored == 4
    assert out.notes == ["4 messages not stored: never-store rules 'Work HR', 'Doctor', 'Diagnosis' matched"]


def test_a_wall_rule_covers_its_compartments(world):
    ns.add_rule(world, "Clinic", "personal", {"from": ["@clinic.test"]})
    out = ingest(world, [_note("results", GMAIL, "health", author=Participant(email="nurse@clinic.test"))])
    assert out.not_stored == 1


def test_nothing_of_a_dropped_message_is_kept(world, tmp_path):
    ns.add_rule(world, "HR", "everywhere", {"subject": ["performance improvement plan"]})
    out = store(world, "message", [{"source": "email", "id": "hr1@acme.test", "from": {"email": "hr@acme.test"},
                                    "subject": "Your performance improvement plan", "when": "2026-12-01T10:00:00Z",
                                    "text": "Zebra-quartz-unique-words about the plan."}], account="me@acme.test")
    assert out.stored == 0 and out.not_stored == 1
    assert "1 message not stored: never-store rule 'HR' matched" in out.notes
    assert b"Zebra-quartz-unique-words" not in _everything_on_disk(tmp_path)
    r = ns.list_rules(world).rules[0]
    assert r.dropped == 1 and r.last_matched                               # a count and a date, nothing else
    assert out.cursors                                                     # syncing moves on past it


def test_labels_channels_and_people(world):
    ns.add_rule(world, "Private label", "acme", {"label": ["Personal/HR"]})
    ns.add_rule(world, "HR channel", "everywhere", {"channel": ["#hr-private"]})
    out = store(world, "message", [
        {"source": "email", "id": "a1@acme.test", "from": {"email": "boss@acme.test"}, "subject": "hi",
         "when": "2026-12-01T10:00:00Z", "text": "x", "labels": ["Personal/HR"]},
        {"source": "email", "id": "a2@acme.test", "from": {"email": "boss@acme.test"}, "subject": "hi",
         "when": "2026-12-01T10:00:00Z", "text": "y", "labels": ["Inbox"]}], account="me@acme.test")
    assert out.stored == 1 and out.not_stored == 1
    svc.change_context(world, "acme", accounts=["slack:acme"])
    out = store(world, "message", [
        {"source": "slack", "channel": "C1", "channel_name": "hr-private", "id": "1700000000.1", "text": "pay talk"},
        {"source": "slack", "channel": "C2", "channel_name": "general", "id": "1700000000.2", "text": "lunch?"}],
        account="acme")
    assert out.stored == 1 and out.not_stored == 1


def test_whole_phrases_ignoring_capitals(world):
    ns.add_rule(world, "Health", "everywhere", {"text": ["medical leave"]})
    out = ingest(world, [_note("Taking MEDICAL LEAVE next week", GMAIL),
                         _note("Our pipeline health check: medicalleave table is fine", GMAIL)])
    assert [i.not_stored_by for i in out.items] == ["Health", None]


def test_calendar_and_notes(world):
    from kb.services.misc import capture
    ns.add_rule(world, "Therapy", "everywhere", {"text": ["therapy session"]})
    out = store(world, "calendar_event", [{"uid": "t1", "title": "Therapy session", "start": "2026-12-08T09:00:00Z"}],
                context="personal")
    assert out.not_stored == 1 and out.events == 0                          # no timeline entry either
    c = capture(world, "Remember: therapy session moved to Thursday", context="personal")
    assert c.source_id == "" and c.tier == "not_stored" and "never-store rule 'Therapy'" in c.notes[0]


def test_change_and_remove(world):
    rid = ns.add_rule(world, "HR", "acme", {"text": ["disciplinary"]}).rules[0].id
    ns.change_rule(world, rid, level="everywhere")
    assert ingest(world, [_note("a disciplinary note", GMAIL)]).not_stored == 1
    with pytest.raises(KbError):
        ns.change_rule(world, rid, level="")
    ns.remove_rule(world, rid)
    assert ingest(world, [_note("another disciplinary note", GMAIL)]).stored == 1


def test_no_context_called_everywhere(world):
    out = svc.change_context(world, None, new=True, name="Everywhere")
    assert "everywhere" not in {x.id for x in out.contexts}


# ---------------------------------------------------------------- step 2: AI apps suggest, the owner decides
def test_a_suggestion_waits_for_the_owner(world):
    from kb.services import review
    s = ns.suggest(world, "HR", "acme", {"channel": ["#hr-private"]}, reason="the owner asked", suggested_by="Claude")
    assert s.summary == "suggested rule: never store channel #hr-private, in Acme (HR)"
    assert ns.suggest(world, "HR again", "acme", {"channel": "#hr-private"}).already_suggested      # not twice
    assert ns.list_rules(world).rules == []                                     # nothing applies yet
    lines = {p.summary_line for p in review.pending(world, limit=50).proposals}
    assert s.summary in lines
    for fn in (review.confirm, review.reject):                                  # the AI tools cannot settle it
        with pytest.raises(KbError) as e:
            fn(world, s.proposal_id)
        assert e.value.code == "forbidden"
    out = ns.accept(world, s.proposal_id, level="everywhere")                   # the owner changes the level
    r = out.rules[0]
    assert (r.name, r.level, r.when) == ("HR", "everywhere", {"channel": ["#hr-private"]})
    assert r.created_by == "suggested by Claude, confirmed by the owner"
    with pytest.raises(KbError):
        ns.accept(world, s.proposal_id)                                         # settled


def test_a_suggestion_needs_its_level(world):
    with pytest.raises(KbError) as e:
        ns.suggest(world, "Doctor", None, {"from": ["dr@clinic.test"]})
    assert e.value.code == "validation" and "everywhere" in e.value.hint


def test_rejecting_a_suggestion(world):
    s = ns.suggest(world, "HR", "acme", {"text": ["disciplinary"]})
    ns.reject(world, s.proposal_id, "not needed")
    assert ns.list_rules(world).rules == []
    assert ingest(world, [_note("disciplinary meeting", ACME)]).stored == 1


def test_an_app_suggests_only_for_its_contexts(world):
    from kb import contexts
    from kb.services import review
    with contexts.key_limit(["acme"]):
        for level in ("personal", "health", "everywhere"):
            with pytest.raises(KbError) as e:
                ns.suggest(world, "x", level, {"text": ["x"]})
            assert e.value.code == "forbidden"
        s = ns.suggest(world, "HR", "acme", {"text": ["disciplinary"]})
        assert s.proposal_id in {p.id for p in review.pending(world, limit=50).proposals}
    other = ns.suggest(world, "Doctor", "health", {"from": ["dr@clinic.test"]})       # the owner's (no limit)
    with contexts.key_limit(["acme"]):
        assert other.proposal_id not in {p.id for p in review.pending(world, limit=50).proposals}


# ---------------------------------------------------------------- step 3: try it, starter lists
def test_try_it_reads_only(world):
    ingest(world, [_note("Acme: disciplinary meeting Monday", ACME), _note("Acme: lunch?", ACME),
                   _note("Home: a disciplinary board game", GMAIL)])
    t = ns.try_rule(world, "acme", {"text": ["disciplinary"]})
    assert (t.checked, t.matched) == (2, 1) and t.examples[0]["line"].startswith("Acme: disciplinary")
    assert ns.try_rule(world, "everywhere", {"text": ["disciplinary"]}).matched == 2
    assert ns.list_rules(world).rules == []                                   # nothing switched on, nothing dropped
    assert "label" in ns.try_rule(world, "acme", {"label": ["HR"]}).note
    with pytest.raises(KbError):
        ns.try_rule(world, None, {"text": ["x"]})                             # a level, as for a rule


def test_starter_lists_are_off_until_switched_on(world):
    out = ns.list_rules(world)
    assert [s.id for s in out.starters] == ["health", "hr", "legal", "money"] and out.rules == []
    assert all(s.on_at == [] for s in out.starters)
    health = next(s for s in out.starters if s.id == "health")
    assert "pipeline health" not in " ".join(health.when["text"])
    out = ns.add_rule(world, "Health", "personal", health.when, starter="health")
    assert next(s for s in out.starters if s.id == "health").on_at == ["personal"]
    assert ingest(world, [_note("Booked my blood test for Tuesday", GMAIL),
                          _note("The pipeline health check passed", GMAIL)]).not_stored == 1
    with pytest.raises(KbError):
        ns.add_rule(world, "x", "personal", {"text": ["x"]}, starter="nope")
