"""Walls and compartments (D-056): one level of sub-contexts inside a context, routing rules per connector, private
compartments left out unless named — and entries known only from them hidden too."""
import pytest

from kb.content import sources as src_mod
from kb.services import context, messages, overview, sources
from kb.services import contexts as svc
from kb.services.errors import KbError
from kb.services.store import store
from kb.store.commit import commit
from tests.conftest import cs, ent

GMAIL = "glen@gmail.test"


@pytest.fixture
def home(user, emb):
    context.set_embedder(emb)
    e = {"sam": ent("person", "Sam Lee"), "ann": ent("person", "Ann Smith", attributes={"email": "ann@smithlaw.test"})}
    commit(cs(user, entities_upsert=list(e.values())), embedder=emb)
    svc.change_context(user, None, new=True, name="Divorce", parent="personal")
    svc.change_context(user, "divorce", private=True)
    src = sources.change_source(user, "add", type="gmail", name="Personal Gmail", context="personal",
                                settings={"account": GMAIL}).sources[0]
    for rule in ({"when": {"from": ["@smithlaw.test"]}, "context": "divorce"},
                 {"when": {"text": ["mediation", "custody"]}, "context": "divorce"}):
        sources.change_source(user, "rule_add", id=src.id, rule=rule)
    return e, src


def _mail(i, sender, subject, text):
    return {"source": "email", "id": f"m{i}@x", "from": sender, "subject": subject, "when": "2026-11-0%dT10:00:00Z" % i,
            "text": text}


def _ctx(user, sid):
    return src_mod.load(context.ctx(user).cp, sid).context


def test_rules_file_each_email_and_private_compartments_stay_out(user, home):
    e, src = home
    out = store(user, "message", [
        _mail(1, {"name": "Ann Smith", "email": "ann@smithlaw.test"}, "Next steps", "Sam Lee signed the papers."),
        _mail(2, {"name": "Mum", "email": "mum@home.test"}, "Sunday", "Sam Lee is coming to lunch."),
        _mail(3, {"name": "Mediator", "email": "m@calm.test"}, "Mediation date", "Tuesday at 10.")],
        account=GMAIL, connector=src.id)
    assert out.stored == 3 and out.routed == {"divorce": 2}
    lawyer, mum, mediator = (i.source_id for i in out.items)
    assert (_ctx(user, lawyer), _ctx(user, mum), _ctx(user, mediator)) == ("divorce", None, "divorce")

    found = lambda **kw: {r.source_id for r in messages.search_messages(user, "Sam Lee Tuesday", **kw).results}
    assert found() == {mum}                                                   # private: not in "everything"
    assert found(context="personal") == {mum}                                 # nor in its wall
    assert found(context="divorce") == {lawyer, mediator}                     # only when named

    names = lambda c=None: {n.name for n in overview.list_nodes(user, context=c, limit=200).nodes}
    assert "Sam Lee" in names() and "Ann Smith" not in names()                # the lawyer: known only from Divorce
    assert "Ann Smith" not in names("personal")
    assert names("divorce") >= {"Ann Smith", "Sam Lee"}                       # the people its messages involve


def test_applying_rules_refiles_what_is_already_stored(user, home):
    e, src = home
    text_rule = sources.list_sources(user).sources[0].rules[1]               # leave only the lawyer rule
    sources.change_source(user, "rule_remove", id=src.id, rule_id=text_rule.id)
    sid = store(user, "message", [_mail(4, {"name": "Bob", "email": "bob@x.test"}, "Custody", "The custody schedule.")],
                account=GMAIL, connector=src.id).items[0].source_id
    assert _ctx(user, sid) is None                                            # no rule for it yet: the default
    sources.change_source(user, "rule_add", id=src.id, rule={"when": {"subject": ["custody"]}, "context": "divorce"})
    applied = sources.change_source(user, "apply_rules", id=src.id).applied
    assert applied["checked"] == 1 and applied["refiled"] == 1 and _ctx(user, sid) == "divorce"


def test_rules_and_compartments_are_checked(user, home):
    e, src = home
    with pytest.raises(KbError, match="at least one condition"):
        sources.change_source(user, "rule_add", id=src.id, rule={"when": {}, "context": "divorce"})
    with pytest.raises(KbError, match="no condition"):
        sources.change_source(user, "rule_add", id=src.id, rule={"when": {"colour": ["red"]}, "context": "divorce"})
    with pytest.raises(KbError, match="no context called"):
        sources.change_source(user, "rule_add", id=src.id, rule={"when": {"from": ["a@b.c"]}, "context": "mars"})
    with pytest.raises(KbError, match="one level deep"):
        svc.change_context(user, None, new=True, name="Assets", parent="divorce")
    out = svc.list_contexts(user)
    assert next(x for x in out.contexts if x.id == "divorce").parent == "personal"
    r = sources.list_sources(user).sources[0].rules
    sources.change_source(user, "rule_down", id=src.id, rule_id=r[0].id)
    assert [x.id for x in sources.list_sources(user).sources[0].rules] == [r[1].id, r[0].id]


def test_two_rules_that_disagree_take_the_first_and_say_so(user, home):
    e, src = home
    svc.change_context(user, None, new=True, name="Family", parent="personal")
    sources.change_source(user, "rule_add", id=src.id, rule={"when": {"text": ["lunch"]}, "context": "family"})
    out = store(user, "message", [_mail(5, {"name": "Ann", "email": "ann@smithlaw.test"}, "Lunch", "lunch?")],
                account=GMAIL, connector=src.id)
    assert out.routed == {"divorce": 1} and "the first" in out.notes[0]
