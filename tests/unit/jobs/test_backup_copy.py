"""Phase 13 step 6 (plan 13.5): a copy of each backup elsewhere; a failed copy fails the job, the local backup stays."""
from kb import config
from kb.jobs import backup as backup_mod
from kb.jobs import registry
from kb.content.store import load_manifest
from kb.services.context import ctx


def _with(monkeypatch, cmd):
    real = config.get
    monkeypatch.setattr(config, "get", lambda *k, default=None, **kw: cmd if k == ("backups", "copy_command")
                        else real(*k, default=default, **kw))


def test_copy_elsewhere(user, monkeypatch, tmp_path):
    _with(monkeypatch, f"mkdir -p {tmp_path}/off/{{user}} && cp -R {{dir}} {tmp_path}/off/{{user}}/{{date}}")
    b = backup_mod.backup(user)
    assert b["copy"] == "ok"
    assert list((tmp_path / "off" / user).glob("*/knowledge.bundle"))


def test_failed_copy_fails_the_job(user, monkeypatch):
    _with(monkeypatch, "echo no such bucket >&2; exit 3")
    out = registry.run(user, "backup")
    assert "no such bucket" in out or "failed" in out
    assert len(backup_mod.list_backups(user)) == 1                     # the local backup stands
    rec = [j for j in load_manifest(ctx(user).cp).jobs if j.name == "job backup"][-1]
    assert rec.outcome == "failed" and "copy elsewhere" in (rec.detail or "")
