"""Contexts (D-044, D-055): personal and each job kept apart in one memory — the owner makes them, the account a
message came through decides, and anything unclear is sent back to ask; matching and duplicate checks stay within a
context; contacts split by email domain; questions narrowed or not; archived and private contexts left out; entries
in two contexts linked, never merged."""
import pytest
from typer.testing import CliRunner

from kb import contexts
from kb.cli.main import app
from kb.connectors import structured
from kb.content import sources as src_mod
from kb.extract import resolve as resolve_mod
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.retrieve.retrieve import retrieve
from kb.schema.models import Participant, Proposal, ProposedEntity, ProposedLink, Resolution
from kb.services import connectors, context, messages, review
from kb.services import contexts as svc
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import NOW, cs, ent

ACME = "email:glen@acme.test"


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"], attributes={"email": "dev@home.test"}),
         "me": ent("person", "Glen Thomas", aliases=["me"])}
    commit(cs(user, entities_upsert=list(e.values())), embedder=emb)
    svc.change_context(user, None, new=True, name="Acme", domains=["acme.test"])          # the owner's contexts
    svc.change_context(user, "personal", accounts=["email:glen@gmail.com", "contacts:iphone", "calendar:home"])
    return e


def _src(user, sid):
    return src_mod.load(context.ctx(user).cp, sid)


def test_the_account_decides_the_context(user, world):
    kp = KnowledgePaths.for_user(user)
    work = ingest(user, [RawItem(channel="email", text="Budget review moved to Friday.", account=ACME)])
    home = ingest(user, [RawItem(channel="email", text="Dinner at Mum's on Sunday.", account="email:glen@gmail.com")])
    filed = ingest(user, [RawItem(text="Acme pays expenses within 30 days.", context="acme")])
    cx = contexts.load(kp)
    assert cx.of_source(_src(user, work.items[0].source_id).account) == "acme"            # its domain is listed
    assert ACME in cx.get("acme").accounts                                                # and remembered
    assert cx.of_source(_src(user, home.items[0].source_id).account) == "personal"
    assert _src(user, filed.items[0].source_id).account == "context:acme"
    assert [x.id for x in cx.contexts] == ["personal", "acme"]                 # D-055: the memory makes none
    with pytest.raises(KbError, match="which context does this belong to") as e:          # unclear: asked, not filed
        ingest(user, [RawItem(text="Remember to renew the passport.")])
    assert "personal (Personal)" in e.value.hint and "acme (Acme)" in e.value.hint
    with pytest.raises(KbError, match="slack:globex.slack.com is not in any context"):
        ingest(user, [RawItem(channel="slack", text="hi", account="slack:globex.slack.com")])
    told = ingest(user, [RawItem(channel="slack", text="hi", account="slack:globex.slack.com", context="acme")])
    assert contexts.load(kp).of_source(_src(user, told.items[0].source_id).account) == "acme"   # the owner said
    with pytest.raises(KbError, match="no context called 'globex'"):
        ingest(user, [RawItem(text="x", context="globex")])
    svc.change_context(user, "acme", name="Acme", from_="2019", to="2021")
    out = svc.list_contexts(user)
    assert out.to_confirm == []
    assert next(x for x in out.contexts if x.id == "acme").model_dump(by_alias=True)["from"] == "2019"


def test_private_contexts_are_left_out_unless_named(user, world):
    svc.change_context(user, None, new=True, name="Divorce")
    svc.change_context(user, "divorce", private=True)
    ingest(user, [RawItem(text="Mediation about the house is on Tuesday.", context="divorce"),
                  RawItem(text="The house gutters need cleaning on Tuesday.", context="personal")])
    found = lambda **kw: {r.snippet.replace("<b>", "").replace("</b>", "")[:9]
                          for r in messages.search_messages(user, "house Tuesday", **kw).results}
    assert found() == {"The house"}                                         # not in "everything"
    assert found(context="divorce") == {"Mediation"}                        # only when named
    with pytest.raises(KbError, match="cannot be private"):
        svc.change_context(user, "personal", private=True)
    with pytest.raises(KbError, match="still holds"):
        svc.change_context(user, "divorce", remove=True)
    svc.change_context(user, None, new=True, name="Empty")
    assert "empty" not in {x.id for x in svc.change_context(user, "empty", remove=True).contexts}


def test_people_are_matched_within_the_context(user, world):
    e = world
    dev = Participant(name="Dev Patel")
    work = ingest(user, [RawItem(channel="email", text="Dev Patel joins the Monday call.", author=dev,
                                 participants=[Participant(name="Glen Thomas")], account=ACME)])
    seen = {m.entity_id for m in _src(user, work.items[0].source_id).mentions}
    assert e["dev"].id not in seen and e["me"].id in seen         # personal Dev is not the Acme one; the owner is
    note = ingest(user, [RawItem(text="Dev Patel is coming for dinner.", context="personal")])
    assert e["dev"].id in {m.entity_id for m in _src(user, note.items[0].source_id).mentions}   # the owner's note


def test_new_entries_join_the_message_context_and_duplicates_stay_inside(user, world, emb):
    e = world
    sid = ingest(user, [RawItem(channel="email", text="Dev Patel starts on the data team.", account=ACME)]
                 ).items[0].source_id
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW,
                 entities=[ProposedEntity(ref="d", type="person", name="Dev Patel",
                                          resolution=Resolution(decision="match", matched_id=e["dev"].id))])
    p, pairs = resolve_mod.resolve(user, p)
    assert p.entities[0].resolution.decision == "new" and not pairs        # personal Dev not offered as a match
    assert any(n.rule == "other_context" for n in p.notes)
    review_split.store(user, p)
    kp = KnowledgePaths.for_user(user)
    from kb.services import read
    devs = [nodes.load_node(kp, m.id) for m in read.find(user, "Dev Patel", "person").matches]
    assert sorted(str(d.context) for d in devs) == ["None", "acme"]
    acme_dev = next(d for d in devs if d.context == "acme")
    with pytest.raises(KbError, match="different contexts"):
        review.merge(user, e["dev"].id, acme_dev.id)
    out = svc.same_person(user, e["dev"].id, acme_dev.id, "my friend, and at Acme too")
    assert out.contexts == ["personal", "acme"]
    assert svc.same_person(user, acme_dev.id, e["dev"].id).identity_link_id == out.identity_link_id
    sid2 = ingest(user, [RawItem(channel="email", text="Dev Patel sent the deck.", author=Participant(name="Dev Patel"),
                                 account=ACME)]).items[0].source_id
    assert acme_dev.id in {m.entity_id for m in _src(user, sid2).mentions}    # now known in Acme


def test_contacts_split_by_email_domain(user, world):
    connectors.ingest_contacts(user, [structured.Contact(
        name="Ana Kim", emails=["ana@gmail.com", "ana.kim@acme.test"], phones=["555-0101"], organization="Acme",
        title="Engineer", birthday="1990-04-12")], account="iphone")
    kp = KnowledgePaths.for_user(user)
    from kb.services import read
    anas = {str(x.context): x for x in (nodes.load_node(kp, m.id) for m in read.find(user, "Ana Kim", "person").matches)}
    assert set(anas) == {"None", "acme"}
    home, work = anas["None"], anas["acme"]
    assert home.attributes == {"email": "ana@gmail.com", "phone": "555-0101", "birthday": "1990-04-12"}
    assert work.attributes == {"email": "ana.kim@acme.test", "job": "Engineer"}
    assert any(l.type == "works_at" for l in work.links) and not any(l.type == "works_at" for l in home.links)
    links = review._identity_links(context.ctx(user))
    assert any({x.a_id, x.b_id} == {home.id, work.id} and x.relation == "same_as" and x.status == "confirmed"
               for x in links)


def _plan(q, ctx_=None):
    return {"question": q, "mentions": [], "ask": {"what": q}, "answer_shape": "list",
            "constraints": {"context": ctx_} if ctx_ else {}}


def test_questions_narrow_to_a_context_and_leave_archived_out(user, world):
    ingest(user, [RawItem(channel="email", text="The Lisbon offsite is in March.", account=ACME),
                  RawItem(channel="email", text="Our Lisbon holiday is in June.", account="email:glen@gmail.com")])
    found = lambda **kw: {r.snippet.replace("<b>", "").replace("</b>", "")[:10]
                          for r in messages.search_messages(user, "Lisbon", **kw).results}
    assert found() == {"The Lisbon", "Our Lisbon"}
    assert found(context="acme") == {"The Lisbon"} and found(context="personal") == {"Our Lisbon"}
    with pytest.raises(KbError):
        messages.search_messages(user, "Lisbon", context="globex")
    m = retrieve(user, _plan("Lisbon", "acme"))
    assert [p.text[:10] for p in m.passages] == ["The Lisbon"]
    assert "every context was searched" in " ".join(retrieve(user, _plan("Lisbon", "globex")).warnings)

    svc.change_context(user, "acme", archived=True)
    assert found() == {"Our Lisbon"}                                        # a past job: out of normal questions
    assert found(include_archived=True) == {"The Lisbon", "Our Lisbon"}
    assert found(context="acme") == {"The Lisbon"}                          # unless asked about
    svc.change_context(user, "acme", archived=False)

    svc.change_context(user, None, new=True, name="Acme Corp", accounts=["email:glen@acme-corp.test"])
    ingest(user, [RawItem(channel="email", text="Lisbon flights are booked.", account="email:glen@acme-corp.test")])
    assert found(context="acme") == {"The Lisbon"}
    svc.change_context(user, "acme-corp", join="acme")                     # the same job, another address
    assert found(context="acme") == {"The Lisbon", "Lisbon fli"}


def test_contexts_command(user, world):
    r = CliRunner().invoke(app, ["contexts", "set", user, "--new", "--name", "Globex", "--domain", "globex.test",
                                 "--from", "2022"])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(app, ["contexts", "list", user])
    assert '"globex"' in r.output and '"from": "2022"' in r.output
    r = CliRunner().invoke(app, ["contexts", "set", user, "personal", "--archive"])
    assert r.exit_code == 1 and "cannot be archived" in r.output


def test_an_import_file_filed_under_a_context(user, world):
    from kb.connectors.file import folder
    folder(user).mkdir(parents=True, exist_ok=True)
    (folder(user) / "acme.vcf").write_text("BEGIN:VCARD\nVERSION:3.0\nFN:Ana Kim\nEND:VCARD\n")
    r = CliRunner().invoke(app, ["connectors", "run", user, "vcard", "--scope", "acme.vcf", "--context", "acme"])
    assert r.exit_code == 0, r.output
    kp = KnowledgePaths.for_user(user)
    from kb.services import read
    assert [nodes.load_node(kp, m.id).context for m in read.find(user, "Ana Kim", "person").matches] == ["acme"]


def test_people_seen_only_in_a_moved_account_move_with_it(user, world):
    e = world
    gmail = "email:glen@gmail.com"
    sid = ingest(user, [RawItem(channel="email", text="Priya Shah and Sam Lee sent the consulting brief.",
                                account=gmail)]).items[0].source_id
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW,
                 entities=[ProposedEntity(ref=r, type="person", name=n, resolution=Resolution(decision="new"))
                           for r, n in (("p", "Priya Shah"), ("s", "Sam Lee"))])
    p, _ = resolve_mod.resolve(user, p)
    review_split.store(user, p)
    kp = KnowledgePaths.for_user(user)
    from kb.services import read
    person = lambda n: nodes.load_node(kp, read.find(user, n, "person").matches[0].id)
    ingest(user, [RawItem(text="Sam Lee is coming to the barbecue.", context="personal")])   # also in a note
    assert person("Priya Shah").context is None and person("Sam Lee").context is None
    svc.change_context(user, None, new=True, name="Consulting", accounts=[gmail])
    assert person("Priya Shah").context == "consulting"                     # only ever in that account
    assert person("Sam Lee").context is None                                # seen elsewhere too: stays
    assert nodes.load_node(kp, e["dev"].id).context is None


def test_the_conversation_remembers_a_context(user, world):
    """D-046 item 8, the owner's rules: named → remembered; a question about someone outside it clears it; two
    answers in a row from one context set it; nothing found → every context, said so; 'all' clears it."""
    ingest(user, [RawItem(channel="email", text="The Lisbon offsite is in March.", account=ACME),
                  RawItem(channel="email", text="Our Lisbon holiday is in June.", account="email:glen@gmail.com")])
    texts = lambda m: sorted(p.text[:10] for p in m.passages)
    m = retrieve(user, _plan("Lisbon", "acme"))
    assert texts(m) == ["The Lisbon"] and m.searched == "acme only (you said)"
    assert (m.context_memory.context, m.context_memory.set_by) == ("acme", "owner")
    m = retrieve(user, _plan("Lisbon"), memory=m.context_memory)              # the client passes it back
    assert texts(m) == ["The Lisbon"] and m.searched.startswith("acme only (remembered")
    dev = {**_plan("When is Dev Patel coming?"), "mentions": [{"text": "Dev Patel", "type": "person",
                                                                "role": "subject"}]}
    m = retrieve(user, dev, memory=m.context_memory)                          # personal Dev outranks Acme
    assert "'Dev Patel' is not in acme" in m.searched and m.context_memory.context is None
    m = retrieve(user, _plan("offsite"), memory=m.context_memory)
    assert m.context_memory.context is None and m.context_memory.came_from == "acme"
    m = retrieve(user, _plan("offsite March"), memory=m.context_memory)       # the second answer from Acme
    assert (m.context_memory.context, m.context_memory.set_by) == ("acme", "answers")
    assert any("remembered for this conversation" in n for n in m.notes)
    m = retrieve(user, _plan("holiday"), memory=m.context_memory)             # nothing at Acme
    assert "Our Lisbon" in texts(m) and "nothing there, so every context" in m.searched
    assert m.context_memory.context == "acme"
    m = retrieve(user, _plan("Lisbon", "all"), memory=m.context_memory)
    assert texts(m) == ["Our Lisbon", "The Lisbon"] and m.context_memory.context is None


def test_meetings_follow_the_context_they_came_from(user, world):
    """A person linked across contexts brings only the meetings of the contexts searched (D-046 item 10)."""
    from datetime import date
    svc.change_context(user, "acme", accounts=["calendar:work"])
    connectors.ingest_contacts(user, [structured.Contact(name="Ana Kim", emails=["ana@gmail.com",
                                                                                 "ana.kim@acme.test"])],
                               account="iphone")
    connectors.ingest_calendar(user, "work", [structured.CalendarEvent(
        uid="e1", title="Budget review", start=date(2026, 10, 2),
        attendees=[structured.Attendee(name="Ana Kim", email="ana.kim@acme.test")])])
    connectors.ingest_calendar(user, "home", [structured.CalendarEvent(
        uid="e2", title="Ana's birthday dinner", start=date(2026, 10, 9),
        attendees=[structured.Attendee(name="Ana Kim", email="ana@gmail.com")])])
    ana = {**_plan("What have I done with Ana Kim?"), "mentions": [{"text": "Ana Kim", "type": "person",
                                                                    "role": "subject"}]}
    titles = lambda m: sorted(x.title for x in m.encounters)
    assert titles(retrieve(user, ana)) == ["Ana's birthday dinner", "Budget review"]
    assert titles(retrieve(user, {**ana, "constraints": {"context": "personal"}})) == ["Ana's birthday dinner"]
    assert titles(retrieve(user, {**ana, "constraints": {"context": "acme"}})) == ["Budget review"]


def test_joining_contexts_flags_the_duplicates_the_split_made(user, world, emb):
    """D-055 item 7: one job filed as two contexts; once joined, same-named entries go on the review list."""
    svc.change_context(user, None, new=True, name="Acme Slack")
    a = ent("person", "Ana Kim")
    b = ent("person", "Ana Kim")
    t1, t2 = ent("table", "main.sales.vw_orders"), ent("table", "vw_orders")
    a.context, t1.context = "acme", "acme"
    b.context, t2.context = "acme-slack", "acme-slack"
    commit(cs(user, entities_upsert=[a, b, t1, t2]), embedder=emb)
    out = svc.change_context(user, "acme-slack", join="acme")
    assert [x.id for x in out.contexts] == ["personal", "acme"]
    pend = review.pending(user, flags=["merge_candidate"]).proposals
    assert len(pend) == 2 and all("after contexts were joined" in p.summary_line or p.kind == "merge" for p in pend)
    assert svc.flag_duplicates(user, "acme") == 0                       # already on the list: not raised again
