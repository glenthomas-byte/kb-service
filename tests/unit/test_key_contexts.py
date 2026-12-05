"""D-057 step 4: contexts follow the key. An AI app connected with some contexts ticked sees and adds to only those:
searches, questions, lists, single items, the timeline, review lists, contexts and AI tasks. Here the limit is put in
force directly (kb.contexts.key_limit); tests/unit/api/test_key_contexts_api.py does it through a real app key."""
import pytest

from kb import contexts
from kb.ingest.raw import RawItem
from kb.retrieve.retrieve import retrieve
from kb.schema.models import Participant
from kb.services import context, messages, overview, read, review, tasks
from kb.services import contexts as svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.services.store import store
from kb.store.commit import commit
from kb.tasks import queue
from tests.conftest import cs, ent, prov

ACME = "email:glen@acme.test"
GMAIL = "email:glen@gmail.test"


@pytest.fixture
def world(user, emb):
    """Personal (with a private Divorce compartment) and Acme; Sam in personal, Priya at Acme, Ann (the lawyer)
    known only from Divorce; one message in each, all saying "Tuesday"."""
    context.set_embedder(emb)
    e = {"me": ent("person", "Glen Thomas", aliases=["me"]), "sam": ent("person", "Sam Lee"),
         "priya": ent("person", "Priya Shah", context="acme"),
         "ann": ent("person", "Ann Smith", attributes={"email": "ann@smithlaw.test"})}
    commit(cs(user, entities_upsert=list(e.values())), embedder=emb)
    svc.change_context(user, None, new=True, name="Acme", accounts=[ACME])
    svc.change_context(user, "personal", accounts=[GMAIL])
    svc.change_context(user, None, new=True, name="Divorce", parent="personal", private=True)
    out = ingest(user, [
        RawItem(channel="email", text="Sam Lee is coming to lunch on Tuesday.", account=GMAIL),
        RawItem(channel="email", text="Priya Shah moved the budget review to Tuesday.", account=ACME),
        RawItem(channel="email", text="Ann Smith: the papers are signed, hearing on Tuesday.", context="divorce",
                author=Participant(name="Ann Smith", email="ann@smithlaw.test"))])
    e["home_msg"], e["work_msg"], e["divorce_msg"] = (i.source_id for i in out.items)
    return e


def _event(day, who, title, sid):
    from kb.ids import uuid7
    from kb.schema.models import Event
    return Event(id=uuid7(), kind="encounter", occurred_on=day, participants=[who.id], title=title,
                 provenance=prov(sid))


def _plan(q, ctx_=None):
    return {"question": q, "mentions": [], "ask": {"what": q}, "answer_shape": "list",
            "constraints": {"context": ctx_} if ctx_ else {}}


def _found(user, **kw):
    return {r.source_id for r in messages.search_messages(user, "Tuesday", **kw).results}


def test_what_the_key_reaches(user, world):
    cx = contexts.load(context.ctx(user).kp)
    assert contexts.reach(cx) is None                                       # no key limit: everything
    with contexts.key_limit(["personal", "acme"]):
        assert contexts.reach(cx) == {"personal", "acme"}                   # Divorce not ticked
    with contexts.key_limit(["personal", "acme", "divorce"]):
        assert contexts.reach(cx) is None                                   # every context ticked: no limit
    with contexts.key_limit(["acme", "gone"]):
        assert contexts.reach(cx) == {"acme"}                               # unknown ids are ignored


def test_searches_and_questions(user, world):
    w = world
    with contexts.key_limit(["acme"]):
        assert _found(user) == {w["work_msg"]}
        assert {p.source_id for p in retrieve(user, _plan("Tuesday")).passages} == {w["work_msg"]}
        for named in ("personal", "divorce", "nothing-like-it"):          # outside, or unknown: refused alike
            with pytest.raises(KbError) as e:
                _found(user, context=named)
            assert e.value.code == "forbidden"
        m = retrieve(user, _plan("Tuesday", "personal"))                    # a question: as if unknown, in its own
        assert {p.source_id for p in m.passages} == {w["work_msg"]}
    with contexts.key_limit(["personal", "acme"]):
        assert _found(user) == {w["home_msg"], w["work_msg"]}             # private Divorce stays out
        with pytest.raises(KbError):
            _found(user, context="divorce")
    with contexts.key_limit(["divorce"]):                                   # only the compartment ticked
        assert _found(user, context="divorce") == {w["divorce_msg"]}
        assert _found(user) == set()                                        # private: only when named
    assert _found(user, context="divorce") == {w["divorce_msg"]}            # the owner (no key limit): as before


def test_entries_lists_and_single_items(user, world):
    w = world
    names = lambda c=None: {n.name for n in overview.list_nodes(user, context=c, limit=200).nodes}
    with contexts.key_limit(["acme"]):
        assert names() == {"Priya Shah", "Glen Thomas"}                    # the owner's own entry is in every one
        with pytest.raises(KbError):
            names("personal")
        assert {m.name for m in read.find(user, "Sam Lee").matches} == set()
        with pytest.raises(KbError) as e:
            read.get_node(user, w["sam"].id)
        assert e.value.code == "not_found"                                  # outside reads as not there
        assert read.get_node(user, w["priya"].id).entity["name"] == "Priya Shah"
        with pytest.raises(KbError) as e:
            messages.get_source(user, w["home_msg"])
        assert e.value.code == "not_found"
        assert messages.get_source(user, w["work_msg"]).id == w["work_msg"]
    with contexts.key_limit(["personal", "acme"]):
        assert names() >= {"Sam Lee", "Priya Shah"} and "Ann Smith" not in names()   # the lawyer: Divorce only
        with pytest.raises(KbError):
            read.get_node(user, w["ann"].id)
        with pytest.raises(KbError):
            messages.get_source(user, w["divorce_msg"])


def test_facts_about_the_owner_follow_the_key(user, world, emb):
    """The owner's entry is in every context, but its facts are shown only when learned from messages the key
    reaches and when the other end is reached."""
    from tests.conftest import link
    w = world
    commit(cs(user, links_upsert=[
        link(w["me"], "knows", w["priya"], provenance=[prov(w["work_msg"])]),
        link(w["me"], "knows", w["sam"], provenance=[prov(w["home_msg"])]),
        link(w["me"], "knows", w["ann"], provenance=[prov(w["divorce_msg"])])]), embedder=emb)
    others = lambda: {x for x in read.get_node(user, w["me"].id).names.values()} - {"Glen Thomas"}
    assert others() == {"Priya Shah", "Sam Lee", "Ann Smith"}
    with contexts.key_limit(["acme"]):
        assert others() == {"Priya Shah"}
    with contexts.key_limit(["personal", "acme"]):
        assert others() == {"Priya Shah", "Sam Lee"}


def test_timeline(user, world, emb):
    w = world
    commit(cs(user, events_append=[
        _event("2026-11-03", w["priya"], "Budget review", w["work_msg"]),
        _event("2026-11-04", w["sam"], "Lunch", w["home_msg"]),
        _event("2026-11-05", w["ann"], "Hearing", w["divorce_msg"])]), embedder=emb)
    from kb.timeline.timeline import timeline
    titles = lambda: {x.title for x in timeline(user, since="2026-11-01", until="2026-11-30").items}
    assert titles() >= {"Budget review", "Lunch", "Hearing"}
    with contexts.key_limit(["acme"]):
        assert titles() == {"Budget review"}
    with contexts.key_limit(["personal", "acme"]):
        assert titles() == {"Budget review", "Lunch"}


def test_contexts_list_and_menu(user, world):
    with contexts.key_limit(["acme"]):
        assert [x.id for x in svc.list_contexts(user).contexts] == ["acme"]
        assert "divorce" not in contexts.load(context.ctx(user).kp).menu()
    assert {x.id for x in svc.list_contexts(user).contexts} == {"personal", "acme", "divorce"}


def test_store_adds_only_inside(user, world):
    note = [{"source": "chat", "text": "Remember the dentist on Friday."}]
    with contexts.key_limit(["acme"]):
        with pytest.raises(KbError) as e:
            store(user, "message", note, context="personal")
        assert e.value.code == "forbidden"
        with pytest.raises(KbError) as e:
            store(user, "message", note)                                    # no account, no context: say which
        assert e.value.code == "validation" and "acme" in e.value.hint and "personal" not in e.value.hint
        with pytest.raises(KbError) as e:                                   # an account filed under Personal
            store(user, "message", [{"source": "email", "id": "x1@x", "from": {"email": "a@b.test"},
                                     "subject": "Hi", "when": "2026-11-06T10:00:00Z", "text": "Hello"}],
                  account="glen@gmail.test")
        assert e.value.code == "forbidden"
        assert store(user, "message", note, context="acme").stored == 1


def test_tasks_follow_the_key(user, world):
    w = world
    from kb.tasks.queue import TaskPaths
    for f in TaskPaths.for_user(user).open.glob("*.json"):               # start from an empty queue
        f.unlink()
    home = queue.create(user, "test.echo", {"text": "x"})                  # test tasks: anyone may do them
    t_home = queue.create(user, "triage", {"items": []}, parent_ref={"source_ids": [w["home_msg"]]})
    t_work = queue.create(user, "triage", {"items": []}, parent_ref={"source_ids": [w["work_msg"]]})
    t_web = queue.create(user, "decompose", {"question": "?"})              # made by the web: no messages, no key
    with contexts.key_limit(["acme"]):
        t_app = queue.create(user, "decompose", {"question": "?"})          # made for this app
        assert t_app.parent_ref["key_contexts"] == ["acme"]
        waiting = tasks.waiting_by_kind(user)
        got = {t.id for t in tasks.next_tasks(user, limit=50).tasks}
        assert got == {home.id, t_work.id, t_app.id}
        assert waiting.get("triage") == 1 and waiting.get("decompose") == 1
        assert tasks.next_tasks(user).still_waiting == {}                   # nothing more for this app: it stops
        for t in (t_home, t_web):
            with pytest.raises(KbError) as e:
                tasks.get_task(user, t.id)
            assert e.value.code == "not_found"
    assert {t.id for t in tasks.next_tasks(user, limit=50).tasks} == {t_home.id, t_web.id}   # the owner: the rest


def test_review_lists(user, world):
    from kb.ids import uuid7
    from kb.schema.models import Proposal
    from tests.conftest import NOW
    w = world
    ps = {k: Proposal(id=uuid7(), kind="extraction", source_ids=[w[k]], created_at=NOW, flags=["low_confidence"])
          for k in ("home_msg", "work_msg", "divorce_msg")}
    review.save_proposals(user, list(ps.values()))
    ids = lambda **kw: {p.id for p in review.pending(user, limit=50, **kw).proposals}
    assert ids() >= {p.id for p in ps.values()}
    with contexts.key_limit(["acme"]):
        assert ids() == {ps["work_msg"].id}
        with pytest.raises(KbError):
            ids(context="personal")
    with contexts.key_limit(["personal", "acme"]):
        assert ids() == {ps["home_msg"].id, ps["work_msg"].id}


def test_corrections_name_only_entries_inside(user, world):
    w = world
    with contexts.key_limit(["acme"]):
        with pytest.raises(KbError) as e:
            review.correct(user, "Sam is a nurse", node_id=w["sam"].id,
                           changes={"operations": [{"op": "set_detail", "node_id": w["sam"].id, "key": "job",
                                                    "value": "nurse"}]})
        assert e.value.code == "not_found"
