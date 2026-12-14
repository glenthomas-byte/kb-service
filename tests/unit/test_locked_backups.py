"""D-060 step 3: a locked memory's backups are locked too, restore with the key service or the recovery key, and the
weekly drill proves the newest backup opens."""
import platform

import pytest

from kb.crypt import datakeys, lockedfolder, lockfile
from kb.jobs import backup as bk
from kb.services.errors import KbError
from tests.unit.ingest.test_scrub import _everything_on_disk
from tests.unit.test_lockedfolder import WORDS, _found, _note, standard  # noqa: F401 (fixture)

mac = pytest.mark.skipif(platform.system() != "Darwin", reason="disk images are macOS's (Linux: step 5)")


# ---------------------------------------------------------------- one locked file
def test_a_locked_file_round_trips_and_resists_tampering(tmp_path, monkeypatch):
    monkeypatch.setattr(lockfile, "PIECE", 1000)                       # several pieces
    key, other = b"k" * 32, b"o" * 32
    plain = tmp_path / "a.bin"
    plain.write_bytes(WORDS * 400)
    lockfile.lock(plain, tmp_path / "a.locked", key, "u1", "content.tar.zst")
    raw = (tmp_path / "a.locked").read_bytes()
    assert WORDS not in raw and lockfile.is_locked(tmp_path / "a.locked")
    lockfile.unlock(tmp_path / "a.locked", tmp_path / "b.bin", key, "u1", "content.tar.zst")
    assert (tmp_path / "b.bin").read_bytes() == plain.read_bytes()
    bad = [("wrong key", raw, other, "u1", "content.tar.zst"),
           ("another memory", raw, key, "u2", "content.tar.zst"),
           ("another file", raw, key, "u1", "knowledge.bundle"),
           ("changed", raw[:100] + bytes([raw[100] ^ 1]) + raw[101:], key, "u1", "content.tar.zst"),
           ("cut short", raw[:12 + 4 + 1016], key, "u1", "content.tar.zst")]       # only the first piece
    for why, data, k, user, role in bad:
        (tmp_path / "x.locked").write_bytes(data)
        with pytest.raises(KbError):
            lockfile.unlock(tmp_path / "x.locked", tmp_path / "x.bin", k, user, role)
        assert not (tmp_path / "x.bin").exists(), why                   # nothing half-written


# ---------------------------------------------------------------- backups of a locked memory
@mac
def test_backups_are_locked(user, standard, tmp_path):
    _note(user, f"{WORDS.decode()} in a backup")
    bk.backup(user)                                                     # plain, before switching on
    lockedfolder.switch_on(user)                                        # takes one more, then locks them all
    bk.backup(user)
    found = bk.list_backups(user)
    assert found
    for d in found:
        names = sorted(p.name for p in d.iterdir())
        assert names == ["backup.json", "content.tar.zst.locked", "keys.json", "knowledge.bundle.locked"]
    assert WORDS not in _everything_on_disk(tmp_path / "backups")
    assert not (tmp_path / "users" / user / ".backup-work").exists()


@mac
def test_restore_through_the_key_service(user, standard):
    from kb.services.context import embedder
    _note(user, f"{WORDS.decode()} to restore")
    lockedfolder.switch_on(user)
    r = bk.restore(bk.list_backups(user)[-1], "again", embedder=embedder())
    assert r["differences"] == [] and r["locked"] and r["recovery_key"].startswith("KBR1-")
    assert lockedfolder.state("again") == {"on": True, "open": True}    # restored into a new locked memory
    assert _found("again") == 1


@mac
def test_restore_with_only_the_recovery_key(user, standard, tmp_path):
    from kb.services.context import embedder
    _note(user, f"{WORDS.decode()} after a disaster")
    recovery = lockedfolder.switch_on(user)
    lockedfolder.close_all()
    datakeys.forget()
    (tmp_path / "keyservice.key").unlink()                              # the key service's main key is gone
    newest = bk.list_backups(user)[-1]
    with pytest.raises(KbError) as e:
        bk.restore(newest, "rescued", embedder=embedder())
    assert e.value.code == "locked" and not lockedfolder.is_on("rescued")
    r = bk.restore(newest, "rescued", embedder=embedder(), recovery_key=recovery)
    assert r["differences"] == [] and _found("rescued") == 1


@mac
def test_the_weekly_drill(user, standard, tmp_path):
    recovery = lockedfolder.switch_on(user)
    out = bk.restore_check(user)
    assert "locked, opened through the key service" in out and "matches the current recovery key" in out
    assert "with the recovery key" in bk.restore_check(user, recovery_key=recovery)
    assert not list((tmp_path / "users").glob("restore-check-*"))       # the scratch memory is gone
    datakeys.new_recovery_key(user)
    assert "an earlier recovery key" in bk.restore_check(user)          # the owner is told
    bad = recovery[:10] + ("A" if recovery[10] != "A" else "B") + recovery[11:]   # (the last letter is only padding)
    with pytest.raises(KbError):
        bk.restore_check(user, recovery_key=bad)
