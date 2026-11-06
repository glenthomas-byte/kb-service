"""storage.content_root (D-024 item 3): every user's messages on another disk, the knowledge area where it was —
created, listed, searched, backed up, restored and removed there."""
import pytest

from kb import config
from kb.content.layout import ContentPaths
from kb.ingest.raw import RawItem
from kb.jobs import backup as bk
from kb.jobs import scheduler
from kb.services import context
from kb.services.ingest import ingest
from kb.services.messages import search_messages
from kb.store.layout import remove_user, user_root
from kb.store.users import init_user


@pytest.fixture
def elsewhere(users_root, tmp_path, monkeypatch, emb):
    monkeypatch.setenv("KB__STORAGE__CONTENT_ROOT", str(tmp_path / "bigdisk"))
    config.load(reload=True)
    context.set_embedder(emb)
    yield tmp_path / "bigdisk"
    monkeypatch.delenv("KB__STORAGE__CONTENT_ROOT")
    config.load(reload=True)


def test_messages_live_on_the_other_disk(elsewhere, emb):
    init_user("u1", embedder=emb)
    assert ContentPaths.for_user("u1").root == elsewhere / "u1"
    assert not (user_root("u1") / "content").exists() and (user_root("u1") / "knowledge").is_dir()
    ingest("u1", [RawItem(text="The Lisbon offsite moves to March.")])
    assert any((elsewhere / "u1" / "inbox").rglob("*.json"))
    assert scheduler.users() == ["u1"]
    assert search_messages("u1", "Lisbon offsite").results


def test_backup_and_restore_keep_the_layout(elsewhere, emb):
    init_user("u1", embedder=emb)
    ingest("u1", [RawItem(text="Dev started at Acme last week.")])
    bk.backup("u1")
    r = bk.restore(bk.list_backups("u1")[-1], "u2", embedder=emb)
    assert r["differences"] == [] and r["rebuild"]["sources"] == 1
    assert (elsewhere / "u2" / "manifest.json").exists() and not (user_root("u2") / "content").exists()
    remove_user("u2")
    assert not (elsewhere / "u2").exists() and not user_root("u2").exists()
