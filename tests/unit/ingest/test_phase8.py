"""Phase 8 (plan A.8, D-041): email, calendar, call transcripts and contacts — pushed by a client or imported from
export files — become messages, timeline entries and import proposals; backfills go in pages."""
from datetime import datetime, timedelta, timezone

import pytest

from kb import timeutil
from kb.connectors import base, importers, structured
from kb.content import sources as src_mod
from kb.services import context, review
from kb.store import events as events_mod
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from tests.conftest import cs, ent

MBOX = b"""From dev@acme.test Thu Oct 29 09:00:00 2026
From: Dev Patel <dev@acme.test>
To: Glen Thomas <glen@home.test>
Subject: Offsite in Lisbon
Date: Thu, 29 Oct 2026 09:00:00 +0000
Message-ID: <m1@acme.test>
Content-Type: text/plain; charset=utf-8

Hi Glen, the offsite moves to Lisbon in March.

From dev@acme.test Thu Oct 29 10:00:00 2026
From: Dev Patel <dev@acme.test>
To: Glen Thomas <glen@home.test>
Subject: Re: Offsite in Lisbon
Date: Thu, 29 Oct 2026 10:00:00 +0000
Message-ID: <m2@acme.test>
In-Reply-To: <m1@acme.test>
References: <m1@acme.test>
MIME-Version: 1.0
Content-Type: multipart/mixed; boundary="b1"

--b1
Content-Type: text/html; charset=utf-8

<p>Agenda attached.<br>Dev</p>
--b1
Content-Type: application/pdf
Content-Disposition: attachment; filename="agenda.pdf"
Content-Transfer-Encoding: base64

JVBERi0xLjQK
--b1--
"""


def _ics(now: datetime) -> str:
    d = lambda days: (now + timedelta(days=days)).strftime("%Y%m%d")
    return f"""BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:standup-1
SUMMARY:Team standup
DTSTART:{d(-14)}T150000Z
DTEND:{d(-14)}T151500Z
RRULE:FREQ=WEEKLY;COUNT=4
EXDATE:{d(-7)}T150000Z
ORGANIZER;CN=Dev Patel:mailto:dev@acme.test
ATTENDEE;CN=Dev Patel;PARTSTAT=ACCEPTED:mailto:dev@acme.test
ATTENDEE;CN=Theo Brooks;PARTSTAT=DECLINED:mailto:theo@acme.test
END:VEVENT
BEGIN:VEVENT
UID:standup-1
RECURRENCE-ID:{d(0)}T150000Z
SUMMARY:Team standup (moved)
DTSTART:{d(1)}T160000Z
DTEND:{d(1)}T161500Z
END:VEVENT
BEGIN:VEVENT
UID:dinner-9
SUMMARY:Dinner with Ana
DTSTART;VALUE=DATE:{d(10)}
STATUS:CANCELLED
LOCATION:Sala Thai\\, Boulder
END:VEVENT
END:VCALENDAR
"""


VTT = """WEBVTT

1
00:00:01.000 --> 00:00:04.000
Dev Patel: Morning all, quick sync on the launch.

2
00:00:04.500 --> 00:00:09.000
Glen Thomas: The Lisbon offsite is confirmed for March.
That means we freeze scope in February.

3
00:00:09.500 --> 00:00:12.000
Glen Thomas: Any blockers?
"""

VCF = """BEGIN:VCARD
VERSION:3.0
FN:Ana Kim
N:Kim;Ana;;;
NICKNAME:Annie
EMAIL;TYPE=work:ana@globex.test
TEL;TYPE=cell:+1 555 0100
ORG:Globex;Research
TITLE:Data scientist
BDAY:1990-04-12
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:Dev Patel
EMAIL:dev@acme.test
ORG:Acme Labs
END:VCARD
"""


@pytest.fixture
def world(user, emb, tmp_path, monkeypatch):
    context.set_embedder(emb)
    monkeypatch.setenv("KB_IMPORTS_DIR", str(tmp_path / "imports"))
    (tmp_path / "imports" / user).mkdir(parents=True)
    e = {"me": ent("person", "Glen Thomas", aliases=["me", "glen@home.test"]),
         "dev": ent("person", "Dev Patel", aliases=["dev@acme.test"], attributes={"email": "dev@acme.test"}),
         "acme": ent("organization", "Acme Labs")}
    commit(cs(user, entities_upsert=list(e.values())), embedder=emb)
    return e, tmp_path / "imports" / user


def _events(user):
    kp = KnowledgePaths.for_user(user)
    return events_mod.latest([ev for y in events_mod.years(kp) for ev in events_mod.read_year(kp, y)])


def test_mbox_import(user, world):
    e, d = world
    (d / "mail.mbox").write_bytes(MBOX)
    r = base.run(user, "mbox", "mail.mbox")
    assert r.stored == 2 and r.error is None and r.cursor_after == "2/2"
    again = base.run(user, "mbox", "mail.mbox")
    assert again.stored == 0                                         # continues from its position
    c = context.ctx(user)
    srcs = [s for _, s in src_mod.iter_all(c.cp) if s.channel == "email"]
    first = next(s for s in srcs if s.external_id == "<m1@acme.test>")
    reply = next(s for s in srcs if s.external_id == "<m2@acme.test>")
    assert first.context_ref == reply.context_ref == "<m1@acme.test>"  # one thread
    assert "Agenda attached." in reply.text and "<p>" not in reply.text
    assert reply.content_pointers[0].kind == "attachment" and "agenda.pdf" in reply.content_pointers[0].excerpt
    assert {m.entity_id for m in first.mentions} >= {e["dev"].id}      # the sender is a known person
    assert not _events(user)                                         # no timeline entry per email


def test_calendar_import_and_moves(user, world):
    e, d = world
    now = timeutil.now_utc()
    (d / "cal.ics").write_text(_ics(now))
    r = base.run(user, "ics", "cal.ics")
    assert r.error is None
    evs = _events(user)
    standups = sorted((ev for ev in evs if (ev.title or "").startswith("Team standup")), key=lambda x: x.occurred_on)
    # 4 weekly from 14 days ago: -14, -7 excluded (EXDATE), today's moved to tomorrow (RECURRENCE-ID), +7
    assert len(standups) == 3
    moved_one = next(ev for ev in standups if ev.title == "Team standup (moved)")
    tomorrow_16z = datetime.combine((now + timedelta(days=1)).date(), datetime.min.time(), timezone.utc) \
        + timedelta(hours=16)
    assert moved_one.occurred_on == timeutil.local_date(tomorrow_16z).isoformat()
    assert moved_one.status == "planned" and standups[-1].status == "planned"
    assert standups[0].status == "happened" and standups[0].kind == "meeting" and standups[0].at
    assert e["me"].id in standups[0].participants and e["dev"].id in standups[0].participants
    dinner = next(ev for ev in evs if ev.title == "Dinner with Ana")
    assert dinner.status == "cancelled" and dinner.attributes["location"] == "Sala Thai, Boulder"
    # the client sends a change: the moved standup moves again → the earlier date is withdrawn
    moved = structured.CalendarEvent(uid=moved_one.attributes["calendar_uid"],
                                     title="Team standup (moved)", start=now + timedelta(days=2, hours=1))
    from kb.services import connectors
    out = connectors.ingest_calendar(user, "primary", [moved])
    assert out.events == 1
    later = [ev for ev in _events(user) if ev.title == "Team standup (moved)"]
    assert len(later) == 1 and later[0].occurred_on == timeutil.local_date(now + timedelta(days=2, hours=1)).isoformat()


def test_transcript_import(user, world):
    e, d = world
    (d / "2026-10-30 14.05 Launch sync.vtt").write_text(VTT)
    r = base.run(user, "transcript", "2026-10-30 14.05 Launch sync.vtt")
    assert r.stored == 1 and r.error is None
    s = next(s for _, s in src_mod.iter_all(context.ctx(user).cp) if s.channel == "zoom")
    assert "Glen Thomas: The Lisbon offsite is confirmed for March. That means we freeze scope in February. " \
           "Any blockers?" in s.text                                  # one speaker's lines joined
    assert {p.name for p in s.participants} == {"Dev Patel", "Glen Thomas"}
    call = next(ev for ev in _events(user) if ev.kind == "call")
    assert call.occurred_on == "2026-10-30" and call.at == "14:05" and call.title == "Launch sync"
    assert {e["me"].id, e["dev"].id} <= set(call.participants)


def test_long_call_is_split(user, world):
    t = structured.CallTranscript(call_id="c1", title="All hands", started_at=datetime(2026, 10, 1, tzinfo=timezone.utc),
                                  utterances=[structured.Utterance(speaker=f"S{i % 3}", text="word " * 1000)
                                              for i in range(30)])
    items = structured.transcript_items(t)
    assert len(items) > 1 and len({i.context_ref for i in items}) == 1
    assert all(len(i.text) <= 50_000 for i in items)


def test_contacts_become_import_proposals(user, world):
    e, d = world
    (d / "contacts.vcf").write_text(VCF)
    r = base.run(user, "vcard", "contacts.vcf")
    assert r.stored == 2 and r.error is None
    kp = KnowledgePaths.for_user(user)
    from kb.services import read
    ana = read.find(user, "Ana Kim", "person").matches
    assert ana, "a new person from the contact"
    a = nodes.load_node(kp, ana[0].id)
    assert a.attributes["email"] == "ana@globex.test" and a.attributes["birthday"] == "1990-04-12"
    assert "Annie" in a.aliases
    assert any(l.type == "works_at" for l in a.links)
    dev = nodes.load_node(kp, e["dev"].id)                           # matched by email, not a second Dev
    assert any(l.type == "works_at" and e["acme"].id in (l.from_id, l.to_id) for l in dev.links)
    assert len(read.find(user, "Dev Patel", "person").matches) == 1
    props = [p for p in review._all_proposals(context.ctx(user)) if p.kind == "import"]
    assert len(props) == 2


def test_push_email_cursor(api, user, world):
    msg = {"message_id": "<x1@a>", "subject": "Hello", "from": {"name": "Dev Patel", "email": "dev@acme.test"},
           "to": [{"email": "glen@home.test"}], "date": "2026-10-31T08:00:00Z", "text": "Lunch Friday?"}
    r = api.post("/api/connectors/email/ingest", json={"account": "glen@home.test", "messages": [msg]}).json()
    assert r["stored"] == 1 and r["cursor"] == "2026-10-31T08:00:00Z"
    older = {**msg, "message_id": "<x0@a>", "date": "2026-10-01T08:00:00Z"}
    r = api.post("/api/connectors/email/ingest", json={"account": "glen@home.test", "messages": [msg, older]}).json()
    assert r["duplicates"] == 1 and r["cursor"] == "2026-10-31T08:00:00Z"   # never moved back
    st = api.get("/api/ingest/status").json()
    assert st["cursors"]["email:glen@home.test"] == "2026-10-31T08:00:00Z"


def test_backfill_in_pages(user, world, monkeypatch):
    e, d = world
    monkeypatch.setattr(importers, "PAGE", 1)
    (d / "mail.mbox").write_bytes(MBOX)
    r = base.run(user, "mbox", "mail.mbox", max_pages=1)
    assert r.stored == 1 and r.cursor_after == "1/2"
    r = base.run(user, "mbox", "mail.mbox", max_pages=1)
    assert r.stored == 1 and r.cursor_after == "2/2"


def test_rebuild_keeps_the_calendar_index(user, world, emb):
    from kb.store.rebuild import rebuild
    e, d = world
    (d / "cal.ics").write_text(_ics(timeutil.now_utc()))
    base.run(user, "ics", "cal.ics")
    kp = KnowledgePaths.for_user(user)
    before = (kp.indexes / "calendar.json").read_text()
    (kp.indexes / "calendar.json").unlink()
    rebuild(user, embedder=emb)
    assert (kp.indexes / "calendar.json").read_text() == before
