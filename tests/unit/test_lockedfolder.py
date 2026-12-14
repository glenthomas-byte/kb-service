"""D-060 step 2: the locked folder. A memory switched on lives in an encrypted disk image (macOS), opened with its
data key at its usual folder: everything works unchanged, nothing is readable on disk while it is closed."""
import platform

import pytest

from kb import config
from kb.crypt import datakeys, lockedfolder
from kb.ingest.raw import RawItem
from kb.services import context, messages
from kb.services.errors import KbError
from kb.services.ingest import ingest
from tests.unit.ingest.test_scrub import _everything_on_disk

pytestmark = pytest.mark.skipif(platform.system() != "Darwin", reason="disk images are macOS's (Linux: step 5)")
WORDS = b"Zebra-quartz-locked-words"


@pytest.fixture
def standard(monkeypatch, emb):
    context.set_embedder(emb)
    monkeypatch.setenv("KB__ENCRYPTION__MODE", "standard")
    config.load(reload=True)
    yield
    lockedfolder.close_all()
    datakeys.forget()
    monkeypatch.delenv("KB__ENCRYPTION__MODE")
    config.load(reload=True)


def _found(user, q="Zebra-quartz-locked-words"):
    return len(messages.search_messages(user, q, None, None, None, None, None, None, 10).results)


def _note(user, text):
    return ingest(user, [RawItem(channel="email", text=text, context="personal")])


def test_refused_while_switched_off(user):
    with pytest.raises(KbError) as e:
        lockedfolder.switch_on(user)
    assert e.value.code == "forbidden" and not lockedfolder.is_on(user)


def test_switch_on_works_unchanged_and_nothing_readable(user, standard, tmp_path):
    _note(user, f"Remember: {WORDS.decode()} for the lock test")
    assert _found(user) == 1
    recovery = lockedfolder.switch_on(user)
    assert recovery.startswith("KBR1-")
    assert lockedfolder.state(user) == {"on": True, "open": True}
    assert not (tmp_path / "users" / f".{user}.plain-old").exists()            # the old copy is gone
    assert (tmp_path / "backups" / user).exists()                              # a backup was taken first
    assert _found(user) == 1                                                   # searching works unchanged
    _note(user, "Zebra-quartz-locked-words again, after the switch")           # and saving
    assert _found(user) == 2
    lockedfolder.close(user)
    assert not lockedfolder.is_open(user)
    assert WORDS not in _everything_on_disk(tmp_path / "users")                # closed: nothing readable
    assert _found(user) == 2                                                   # opens again on first use
    assert lockedfolder.is_open(user)


def test_locked_while_the_key_service_is_away(user, standard, tmp_path):
    lockedfolder.switch_on(user)
    lockedfolder.close(user)
    (tmp_path / "keyservice.key").rename(tmp_path / "away.key")
    with pytest.raises(KbError) as e:
        _found(user)
    assert e.value.code == "locked"
    assert not lockedfolder.is_open(user) and not (tmp_path / "users" / user).exists()   # nothing made in its place
    from kb.jobs.scheduler import users
    assert user not in users()                                                 # the others carry on
    (tmp_path / "away.key").rename(tmp_path / "keyservice.key")
    assert user in users()


def test_switch_off_brings_back_a_plain_folder(user, standard, tmp_path):
    _note(user, f"{WORDS.decode()} before")
    lockedfolder.switch_on(user)
    _note(user, f"{WORDS.decode()} while locked")
    lockedfolder.switch_off(user)
    assert lockedfolder.state(user) == {"on": False, "open": False}
    assert not datakeys.has_key(user) and not list((tmp_path / "users").glob("*.sparsebundle"))
    assert _found(user) == 2


def test_switching_off_is_allowed_when_the_setting_is_off(user, standard, monkeypatch):
    lockedfolder.switch_on(user)
    monkeypatch.setenv("KB__ENCRYPTION__MODE", "off")
    config.load(reload=True)
    lockedfolder.switch_off(user)
    assert not lockedfolder.is_on(user)


def test_a_failed_switch_leaves_the_memory_as_it_was(user, standard, monkeypatch, tmp_path):
    _note(user, f"{WORDS.decode()} safe")
    real = lockedfolder._copy

    def bad_copy(src, dst):
        real(src, dst)
        (dst / "knowledge" / "manifest.json").write_text("{}")                 # the copy differs
        if lockedfolder._digest(src) != lockedfolder._digest(dst):
            raise KbError("internal", "the copy does not match the original; nothing was changed")
    monkeypatch.setattr(lockedfolder, "_copy", bad_copy)
    with pytest.raises(KbError):
        lockedfolder.switch_on(user)
    assert not lockedfolder.is_on(user) and not datakeys.has_key(user)
    assert sorted(p.name for p in (tmp_path / "users").iterdir() if not p.name.startswith(".ready")) == [user]
    assert _found(user) == 1


def test_removing_a_user_removes_its_image_and_key(user, standard, tmp_path):
    from kb.store.layout import remove_user
    lockedfolder.switch_on(user)
    remove_user(user)
    assert not lockedfolder.is_on(user) and not datakeys.has_key(user)
    assert not (tmp_path / "users" / user).exists()
