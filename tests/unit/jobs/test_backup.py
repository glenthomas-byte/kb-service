"""Phase 10 step 4: backups and restore (plan 10.1, 10.4, D-034 item 1)."""
import json
from datetime import timedelta

import pytest

from kb import timeutil
from kb.ingest.raw import RawItem
from kb.jobs import backup as bk
from kb.jobs import registry, scheduler
from kb.services import context
from kb.services.ingest import ingest
from kb.services.read import find
from kb.store import git, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths, user_root
from tests.conftest import cs, ent, link

NOW = timeutil.now_utc()


@pytest.fixture
def world(user, emb):
    context.set_embedder(emb)
    dev, acme = ent("person", "Dev Patel"), ent("organization", "Acme")
    commit(cs(entities_upsert=[dev, acme], links_upsert=[link(dev, "works_at", acme)]), embedder=emb)
    out = ingest(user, [RawItem(text="Dev started at Acme last week."), RawItem(text="Lunch with Priya on Friday.")])
    from kb.content import sources as src_mod
    from kb.content.layout import ContentPaths
    cp = ContentPaths.for_user(user)
    sid = out.items[0].source_id
    src_mod.index_append(cp, [src_mod.index_row(cp, src_mod.load(cp, sid), src_mod.locate(cp, sid))])  # as a move does
    return dev, acme


def test_backup_restore_gives_back_the_same_memory(user, world, emb):
    dev, _ = world
    b = bk.backup(user, NOW)
    folder = bk.list_backups(user)[-1]
    assert {p.name for p in folder.iterdir()} == {"knowledge.bundle", "content.tar.zst", "backup.json"}
    assert b["sources"] == 2 and b["counts"]["person"] == 1
    r = bk.restore(folder, "u2", embedder=emb)
    assert r["differences"] == [] and r["rebuild"]["invalid"] == [] and r["rebuild"]["sources"] == 2
    k2 = KnowledgePaths.for_user("u2")
    assert nodes.load_node(k2, dev.id).name == "Dev Patel"
    assert [m.id for m in find("u2", "Dev Patel").matches][:1] == [dev.id]
    assert {x["sha"] for x in git.log(KnowledgePaths.for_user(user).root, 50)} <= \
        {x["sha"] for x in git.log(k2.root, 50)}                                                       # history kept
    assert json.loads(k2.manifest.read_text())["user_id"] == "u2"
    commit(cs(user="u2", entities_upsert=[ent("person", "Priya")]), embedder=emb)                  # a working user
    with pytest.raises(bk.BackupError, match="already exists"):
        bk.restore(folder, "u2", embedder=emb)


def test_keeps_the_last_14_and_replaces_a_same_day_run(user, world):
    for i in range(16):
        bk.backup(user, NOW - timedelta(days=20 - i))
    bk.backup(user, NOW - timedelta(days=5))
    names = [p.name for p in bk.list_backups(user)]
    assert len(names) == 14 and names[-1] == timeutil.local_date(NOW - timedelta(days=5)).isoformat()


def test_restore_check_job_and_scratch_user_is_never_a_real_user(user, world):
    assert registry.run(user, "restore_check", NOW) == "no backup yet"
    assert registry.run(user, "backup", NOW).startswith("backup ")
    out = registry.run(user, "restore_check", NOW)
    assert out.startswith("backup ") and "restored and matched" in out
    assert not user_root(f"{bk.SCRATCH_PREFIX}{user}").exists() and scheduler.users() == [user]


def test_restore_check_reports_a_backup_that_does_not_match(user, world):
    bk.backup(user, NOW)
    meta = bk.list_backups(user)[-1] / "backup.json"
    m = json.loads(meta.read_text())
    meta.write_text(json.dumps({**m, "sources": 3}))
    out = registry.run(user, "restore_check", NOW)
    assert out.startswith("failed: BackupError") and "messages" in out
    assert not user_root(f"{bk.SCRATCH_PREFIX}{user}").exists()
