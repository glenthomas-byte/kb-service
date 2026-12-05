"""D-058: secrets are never stored. Code removes keys and passwords from a message before it is saved; the original
appears nowhere afterwards — not the message, the search index, the history or the traces. Every key here is
made up."""
import zlib
from pathlib import Path

import pytest
import zstandard

from kb.content import sources as src_mod
from kb.content.layout import ContentPaths
from kb.ingest.raw import RawItem
from kb.ingest.scrub import clean
from kb.services import context
from kb.services.ingest import ingest

FAKE_KEY = "sk-ant-api03-FAKEfakeFAKEfake0123456789abcdef"
FAKE_PW = "Zq7!fakePw"


@pytest.mark.parametrize("text, kinds", [
    (f"the staging key: {FAKE_KEY}", ["API key"]),
    ("xoxb-1234567890-FAKEfakeFAKE in the config", ["API key"]),
    ("AKIAFAKEFAKEFAKE1234 and ghp_FAKEfakeFAKEfakeFAKEfakeFAKEfake0123", ["API key", "API key"]),
    ("AIzaFAKEfakeFAKEfakeFAKEfakeFAKEfake123 for maps", ["API key"]),
    ("-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktdjEAAAA\n-----END OPENSSH PRIVATE KEY-----", ["private key"]),
    ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJmYWtlIn0.ZmFrZXNpZ25hdHVyZWZha2U", ["sign-in token"]),
    ("Authorization: Bearer FAKEfakeFAKEfake0123456789", ["sign-in token"]),
    ("db at postgres://admin:Fake!Pw9@db.example.test:5432/app", ["password"]),
    ("card 4111 1111 1111 1111 exp 12/27", ["card number"]),
    ("wifi password: hunter2, ok?", ["password"]),
    ("pwd = 'Tr0ub4dor&3'", ["password"]),
    ("Meeting ID: 912 3456 7890 Passcode: 839201", ["password"]),
    ("the password is Summer2024!", ["password"]),
    ("Your PIN: 4821", ["password"]),
    ("client_secret: FAKEfake0123", ["secret"]),
    ("secret: a8f9c0d1e2b3", ["secret"]),
    ("user: bob password: x9y8z7 token: Abc123def456ghi", ["password", "secret"]),
])
def test_always_and_labelled(text, kinds):
    out, found = clean(text)
    assert found == kinds
    assert all(f"[secret removed: {k}]" in out for k in kinds)


@pytest.mark.parametrize("text", [
    "ping me at sam@example.com or +1 415 555 2671, born 1990-04-12, 10 Downing St",   # who people are: kept
    "card 4111111111111112 fails the checksum",
    "order 1234567890123456 and slack ts 1699999999.123456",
    "the password is wrong", "password is 12 characters long", "Passwords 2023 policy update",
    "secret: Santa party on Friday", "token: none", "api key: <your key here>", "the API key is in the vault",
    "password: ********", "already [secret removed: API key] here",
])
def test_left_alone(text):
    assert clean(text) == (text, [])


def test_the_rest_of_the_message_is_kept():
    out, _ = clean(f"Hi Sam, here's the staging key: {FAKE_KEY} — use it until Friday.")
    assert out == "Hi Sam, here's the staging key: [secret removed: API key] — use it until Friday."


def _everything_on_disk(root: Path) -> bytes:
    """Every file under root, decompressed where it can be (stored messages are zstd, history objects zlib)."""
    out = []
    for p in root.rglob("*"):
        if not p.is_file():
            continue
        b = p.read_bytes()
        out.append(b)
        for undo in (lambda x: zstandard.ZstdDecompressor().decompressobj().decompress(x), zlib.decompress):
            try:
                out.append(undo(b))
            except Exception:
                pass
    return b"\n".join(out)


def test_ingest_never_writes_the_original(user, emb, tmp_path):
    context.set_embedder(emb)
    out = ingest(user, [RawItem(channel="chat", text=f"staging key {FAKE_KEY}, wifi password: {FAKE_PW}")])
    item = out.items[0]
    assert out.secrets_removed == 2 and item.secrets_removed == 2
    assert out.notes == ["2 secrets removed before saving (API key, password)"]
    s = src_mod.load(ContentPaths.for_user(user), item.source_id)
    assert s.text == "staging key [secret removed: API key], wifi password: [secret removed: password]"
    assert s.secrets_removed == ["API key", "password"]
    disk = _everything_on_disk(tmp_path)
    assert b"staging key" in disk                                      # the check can see the stored message
    assert FAKE_KEY.encode() not in disk and FAKE_PW.encode() not in disk


def test_same_message_twice_is_one(user, emb):
    context.set_embedder(emb)
    text = f"staging key {FAKE_KEY}"
    first = ingest(user, [RawItem(channel="chat", text=text)])
    again = ingest(user, [RawItem(channel="chat", text=text)])
    assert again.duplicates == 1 and again.items[0].source_id == first.items[0].source_id


def test_store_tells_the_app(user, emb):
    from kb.services.store import store
    context.set_embedder(emb)
    r = store(user, "message", [{"source": "email", "id": "m1@x.test", "from": {"email": "ops@x.test"},
                                 "subject": f"new key {FAKE_KEY}", "when": "2026-12-01T10:00:00Z",
                                 "text": f"password: {FAKE_PW}"}], account="me@x.test")
    assert r.stored == 1 and r.secrets_removed == 2
    assert "2 secrets removed before saving (API key, password)" in r.notes


def test_calendar_title_beside_the_message(user, emb, tmp_path):
    from kb.services.store import store
    context.set_embedder(emb)
    store(user, "calendar_event", [{"uid": "e1", "title": "Standup — Passcode: 839201", "start": "2026-12-08T09:00:00Z",
                                    "description": f"join with pwd = {FAKE_PW}"}])
    disk = _everything_on_disk(tmp_path)
    assert b"839201" not in disk and FAKE_PW.encode() not in disk
