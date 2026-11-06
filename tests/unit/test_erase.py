"""Phase 13 step 3: erasing (plan 13.2, D-038 item 2) leaves no trace in the history, the backups, the indexes or the
operational files; the erasure log records it without the content; it cannot be undone."""
import subprocess

import pytest
from typer.testing import CliRunner

from kb.cli.main import app
from kb.extract import review_split
from kb.ids import uuid7
from kb.ingest.raw import RawItem
from kb.jobs import backup as backup_mod
from kb.schema.models import Proposal, ProposedEntity, ProposedLink, Resolution
from kb.services import context, messages, review
from kb.services.erase import erase, erasure_log, preview
from kb.services.errors import KbError
from kb.services.ingest import ingest
from kb.store import nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths, user_root
from tests.conftest import NOW, cs, ent


def _m(e):
    return ProposedEntity(ref=e.id, type=e.type, name=e.name, resolution=Resolution(decision="match", matched_id=e.id))


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    e = {"dev": ent("person", "Dev Patel", aliases=["Dev"], attributes={"email": "dev.patel@acme.test"}),
         "acme": ent("organization", "Acme Labs"), "me": ent("person", "Glen Thomas", aliases=["me"])}
    commit(cs(user, entities_upsert=list(e.values())), embedder=emb)
    sids = []
    for text, quote in (("Dev Patel works at Acme Labs now, he said over lunch.", "Dev Patel works at Acme Labs"),
                        ("Saw Dev Patel at the Acme Labs offsite in Lisbon.", "Dev Patel at the Acme Labs offsite")):
        sid = ingest(user, [RawItem(text=text)]).items[0].source_id
        review_split.store(user, Proposal(
            id=uuid7(), kind="extraction", source_ids=[sid], created_at=NOW, entities=[_m(e["dev"]), _m(e["acme"])],
            links=[ProposedLink(from_ref=e["dev"].id, type="works_at", to_ref=e["acme"].id, evidence=quote,
                                confidence=0.95)]))
        sids.append(sid)
    backup_mod.backup(user)
    return e, sids


def _everything(repo) -> str:
    """Every object the repository holds, as text."""
    objs = subprocess.run(f"git -C {repo} rev-list --all --objects | cut -d' ' -f1 | "
                          f"git -C {repo} cat-file --batch", shell=True, capture_output=True).stdout
    return objs.decode(errors="ignore")


def _bundle_text(bundle, tmp_path) -> str:
    d = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bundle), str(d)], check=True)
    return _everything(d)


def test_erase_an_entry(user, world, tmp_path):
    e, sids = world
    kp = KnowledgePaths.for_user(user)
    assert "Dev Patel" in _everything(kp.root)
    out = erase(user, entry=e["dev"].id)
    hist = _everything(kp.root)
    for secret in ("Dev Patel", "dev.patel@acme.test", "Dev Patel works at Acme Labs"):
        assert secret not in hist
    assert "Acme Labs" in hist                                      # the other entry stays
    gone = nodes.load_node(kp, e["dev"].id, follow_merges=False)
    assert gone.tombstone and gone.name == "[erased]" and not gone.attributes
    assert all(pv.evidence is None for l in nodes.load_node(kp, e["acme"].id).links for pv in l.provenance)
    assert out.backups_deleted == 1 and len(backup_mod.list_backups(user)) == 1
    assert "Dev Patel" not in _bundle_text(backup_mod.list_backups(user)[0] / "knowledge.bundle", tmp_path)
    log = erasure_log(user)
    assert [(x["kind"], x["id"]) for x in log] == [("entry", e["dev"].id)] and "Dev" not in str(log)
    status = subprocess.run(["git", "-C", str(kp.root), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == ""
    removal = next(p for p in review._all_proposals(context.ctx(user)) if "removed_entry" in p.flags)
    with pytest.raises(KbError):
        review.undo_proposal(user, removal.id)
    with pytest.raises(KbError):
        erase(user, entry=e["dev"].id)


def test_erase_a_message(user, world, tmp_path):
    e, sids = world
    kp = KnowledgePaths.for_user(user)
    task = user_root(user) / "tasks" / "done" / "2026" / "11" / "t1.json"     # an AI task that carried the text
    task.parent.mkdir(parents=True, exist_ok=True)
    task.write_text('{"input": "Dev Patel works at Acme Labs now, he said over lunch."}')
    out = erase(user, message=sids[0])
    hist = _everything(kp.root)
    assert "Dev Patel works at Acme Labs" not in hist
    assert "Dev Patel at the Acme Labs offsite" in hist              # the other message's quote stays
    works = next(l for l in nodes.load_node(kp, e["dev"].id).links if l.type == "works_at")
    assert sids[0] not in {pv.source_id for pv in works.provenance}  # the fact stays, on the other message
    assert not task.exists() and "tasks/done/2026/11/t1.json" in out.files_deleted
    found = messages.search_messages(user, "lunch", None, None, None, None, None, None, 10).results
    assert sids[0] not in {r.source_id for r in found}
    from kb.content import sources as src_mod
    s = src_mod.load(context.ctx(user).cp, sids[0], include_removed=True)
    assert s.text == "" and s.removed_at is not None                # recognised if it comes again
    assert len(backup_mod.list_backups(user)) == 1
    assert erasure_log(user)[-1]["kind"] == "message"


def test_erase_command_asks_for_the_user_id(user, world):
    e, _ = world
    r = CliRunner().invoke(app, ["erase", user, "--entry", e["dev"].id, "--embedder", "fake"], input="nope\n")
    assert r.exit_code == 1 and "not erased" in r.output
    assert nodes.load_node(KnowledgePaths.for_user(user), e["dev"].id).name == "Dev Patel"


@pytest.fixture
def complete_world(user, emb):
    context.set_embedder(emb)
    dev = ent("person", "Dev Patel", aliases=["Dev", "D"], attributes={"email": "dev.patel@acme.test", "phone": "555-0100"})
    acme = ent("organization", "Acme Labs", attributes={"note": "D runs the data team there"})
    commit(cs(user, entities_upsert=[dev, acme]), embedder=emb)
    ids = {}
    for key, text in (("lunch", "Lunch with Dev Patel on Friday, he is moving teams."),
                      ("offsite", "Dev Patel will run the Lisbon offsite."),
                      ("call", "D said the budget is fine, call him on 555-0100 tomorrow."),
                      ("trip", "Plan D for the trip: take the train to Porto.")):
        ids[key] = ingest(user, [RawItem(text=text)]).items[0].source_id
    backup_mod.backup(user)
    return dev, acme, ids


def test_complete_erase_previews_and_takes_what_is_picked(user, complete_world, tmp_path):
    dev, acme, ids = complete_world
    kp = KnowledgePaths.for_user(user)
    p = preview(user, entry=dev.id, complete=True)
    assert {m["id"] for m in p.messages} == {ids["lunch"], ids["offsite"]}      # full name: erased whole
    by_ref = {x.ref: x for x in p.leftovers}
    assert ids["call"] in by_ref and ids["trip"] in by_ref                      # "D" / the phone: for the owner
    assert by_ref[acme.id].value == "D runs the data team there"
    assert p.backups == 1 and any("chat history" in o for o in p.outside)
    keep_trip = [x for x in p.leftovers if x.ref != ids["trip"]]                # "Plan D" is not about Dev
    out = erase(user, entry=dev.id, complete=True, leftovers=keep_trip)
    assert out.messages_erased == 3 and out.leftovers_erased == len(keep_trip)
    hist = _everything(kp.root)
    for secret in ("Dev Patel", "555-0100", "D runs the data team there", "dev.patel@acme.test"):
        assert secret not in hist
    found = {r.source_id for q in ("Lisbon offsite", "budget", "Porto")
             for r in messages.search_messages(user, q, None, None, None, None, None, None, 10).results}
    assert ids["trip"] in found and not found & {ids["lunch"], ids["offsite"], ids["call"]}
    assert nodes.load_node(kp, acme.id).name == "Acme Labs"                     # the organisation stays
    line = erasure_log(user)[-1]
    assert line["kind"] == "entry (complete)" and "id" not in line              # only that it happened, and when
    assert len(backup_mod.list_backups(user)) == 1


def test_complete_is_for_an_entry(user, complete_world):
    _, _, ids = complete_world
    with pytest.raises(KbError):
        preview(user, message=ids["call"], complete=True)


def test_complete_command_shows_the_preview_and_backups(user, complete_world):
    dev, _, _ = complete_world
    r = CliRunner().invoke(app, ["erase", user, "--entry", dev.id, "--complete", "--embedder", "fake"],
                           input="none\nnope\n")
    assert r.exit_code == 1 and "2 message(s) mention" in r.output and "possible leftover" in r.output
    assert "removes all 1 backup(s)" in r.output and "chat history" in r.output
    assert nodes.load_node(KnowledgePaths.for_user(user), dev.id).name == "Dev Patel"
