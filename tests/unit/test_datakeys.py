"""D-060 step 1: each memory's data key, locked by the key service and by a recovery key shown once."""
import json

import pytest

from kb.crypt import datakeys, keyservice
from kb.services.errors import KbError


@pytest.fixture(autouse=True)
def fresh():
    datakeys.forget()
    yield
    datakeys.forget()


def test_off_by_default():
    assert datakeys.mode() == "off"
    assert datakeys.status("u1")["has_key"] is False


def test_the_test_key_file_is_never_the_real_one(tmp_path):
    assert keyservice.key_file() == tmp_path / "keyservice.key"


def test_make_and_open(tmp_path):
    rec, recovery = datakeys.create("u1")
    key = datakeys.data_key("u1")
    assert len(key) == 32
    assert recovery.startswith("KBR1-") and len(recovery.split("-")) == 14
    on_disk = (tmp_path / "users" / "u1.keys.json").read_bytes() + (tmp_path / "keyservice.key").read_bytes()
    assert key not in on_disk and key.hex().encode() not in on_disk           # never stored unlocked
    assert recovery.replace("KBR1-", "").replace("-", "").encode() not in on_disk   # the recovery key neither
    assert oct((tmp_path / "keyservice.key").stat().st_mode)[-3:] == "600"
    datakeys.forget("u1")
    assert datakeys.data_key("u1") == key                                     # unlocked again by the key service
    with pytest.raises(KbError) as e:
        datakeys.create("u1")
    assert e.value.code == "conflict"


def test_kept_in_working_memory_for_a_few_minutes(monkeypatch):
    datakeys.create("u1")
    calls = []
    real = keyservice.LocalKeyFile.unlock
    monkeypatch.setattr(keyservice.LocalKeyFile, "unlock", lambda self, *a: calls.append(1) or real(self, *a))
    datakeys.forget("u1")
    for _ in range(5):
        datakeys.data_key("u1")
    assert len(calls) == 1                                                    # one key-service call, not five
    monkeypatch.setenv("KB__ENCRYPTION__KEY_CACHE_MINUTES", "0")
    from kb import config
    config.load(reload=True)
    try:
        datakeys.forget("u1")
        datakeys.data_key("u1")
        datakeys.data_key("u1")
        assert len(calls) == 3                                                # forgotten at once
    finally:
        monkeypatch.delenv("KB__ENCRYPTION__KEY_CACHE_MINUTES")
        config.load(reload=True)


def test_locked_when_the_key_service_is_gone(tmp_path):
    datakeys.create("u1")
    datakeys.forget("u1")
    (tmp_path / "keyservice.key").rename(tmp_path / "away.key")
    with pytest.raises(KbError) as e:
        datakeys.data_key("u1")
    assert e.value.code == "locked" and "key service unavailable" in e.value.message
    s = datakeys.status("u1")
    assert s["reachable"] is False and "does not exist" in s["problem"]
    (tmp_path / "away.key").rename(tmp_path / "keyservice.key")
    assert len(datakeys.data_key("u1")) == 32                                 # opens again when it is back


def test_a_locked_key_only_opens_its_own_memory(tmp_path):
    datakeys.create("u1")
    datakeys.create("u2")
    users = tmp_path / "users"
    swapped = json.loads((users / "u2.keys.json").read_text())
    swapped["by_service"] = json.loads((users / "u1.keys.json").read_text())["by_service"]
    (users / "u2.keys.json").write_text(json.dumps(swapped))
    datakeys.forget()
    with pytest.raises(KbError) as e:
        datakeys.data_key("u2")
    assert e.value.code == "locked" and "not for this memory" in e.value.message


def test_only_the_recovery_key_left(tmp_path):
    _, recovery = datakeys.create("u1")
    key = datakeys.data_key("u1")
    datakeys.forget()
    (tmp_path / "keyservice.key").unlink()                                    # the key service's main key lost
    with pytest.raises(KbError):
        datakeys.data_key("u1")
    with pytest.raises(KbError) as e:
        datakeys.recover("u1", "KBR1-AAAA-BBBB")
    assert e.value.code == "validation"
    _, other = datakeys.create("u2")
    with pytest.raises(KbError) as e:
        datakeys.recover("u1", other)                                         # another memory's recovery key
    assert "not this memory's" in e.value.message
    rec = datakeys.recover("u1", recovery.lower().replace("-", " "))          # typed loosely: still accepted
    assert rec["recovered_at"]
    datakeys.forget()
    assert datakeys.data_key("u1") == key                                     # locked again by the new main key


def test_a_new_recovery_key_replaces_the_old(tmp_path):
    _, old = datakeys.create("u1")
    new = datakeys.new_recovery_key("u1")
    assert new != old
    with pytest.raises(KbError):
        datakeys.recover("u1", old)
    datakeys.recover("u1", new)


def test_cloud_key_services_are_not_built_yet(monkeypatch):
    from kb import config
    monkeypatch.setenv("KB__ENCRYPTION__KEY_SERVICE", "aws-kms")
    config.load(reload=True)
    try:
        with pytest.raises(KbError) as e:
            datakeys.create("u1")
        assert e.value.code == "not_ready"
        assert datakeys.status("u1")["problem"].startswith("the aws-kms key service is not built yet")
    finally:
        monkeypatch.delenv("KB__ENCRYPTION__KEY_SERVICE")
        config.load(reload=True)


def test_status_on_the_overview(user):
    from kb.services.overview import overview
    e = overview(user).memory_encryption
    assert (e["mode"], e["has_key"], e["service"], e["testing_only"]) == ("off", False, "local-file", True)
    datakeys.create(user)
    e = overview(user).memory_encryption
    assert e["has_key"] and e["reachable"] and e["open_now"] and e["recovery_key_made_at"]
