import os

import pytest
from fastapi.testclient import TestClient

os.environ["KB_CONFIG_LOCAL"] = "/nonexistent/config.local.yaml"   # tests never read this machine's secrets

from kb import config  # noqa: E402
from kb.services import context

from kb import timeutil
from kb.embed.fake import FakeEmbedder
from kb.ids import uuid7
from kb.schema.models import Entity, Event, Link, Provenance


@pytest.fixture(autouse=True)
def users_root(tmp_path, monkeypatch):
    root = tmp_path / "users"
    monkeypatch.setenv("KB_USERS_ROOT", str(root))
    monkeypatch.setenv("KB_BACKUPS_ROOT", str(tmp_path / "backups"))
    monkeypatch.setenv("KB_RERANKER", "fake")          # word overlap: no model download in tests
    for name in ("ACCOUNTS", "SESSIONS", "OAUTH", "TOKENS"):   # sign-in records and keys: never the real deployment/ files
        monkeypatch.setenv(f"KB_{name}_FILE", str(tmp_path / f"{name.lower()}.json"))
    return root


@pytest.fixture
def emb():
    return FakeEmbedder(384)


@pytest.fixture
def user(emb):
    from kb.store.users import init_user
    init_user("u1", embedder=emb)
    return "u1"


@pytest.fixture
def kp(user):
    from kb.store.layout import KnowledgePaths
    return KnowledgePaths.for_user(user)


NOW = timeutil.now_utc()


def prov(source_id=None, **kw):
    return Provenance(source_id=source_id or uuid7(), recorded_at=NOW, recorded_by="user", **kw)


def ent(type_, name, **kw):
    kw.setdefault("created_at", NOW)
    kw.setdefault("updated_at", NOW)
    return Entity(id=kw.pop("id", None) or uuid7(), type=type_, name=name, schema_version="1.1.0+0", **kw)


def link(a, type_, b, **kw):
    return Link(id=kw.pop("id", None) or uuid7(), from_id=a.id, from_type=a.type, type=type_, to_id=b.id,
                to_type=b.type, recorded_at=NOW, provenance=kw.pop("provenance", None) or [prov()], **kw)


def event(occurred_on, *participants, kind="encounter", **kw):
    return Event(id=uuid7(), kind=kind, occurred_on=occurred_on, participants=[p.id for p in participants],
                 provenance=prov(), **kw)


def cs(user="u1", **kw):
    from kb.store.commit import CommitSet
    return CommitSet(user_id=user, reason=kw.pop("reason", "test"), by=kw.pop("by", "user"), **kw)


@pytest.fixture
def api(user, emb, monkeypatch):
    """A test client for the app, in local mode as user u1, with the fake embedder."""
    real_get = config.get

    def get(*keys, **kw):
        if keys == ("auth", "mode"):
            return "local"
        if keys == ("auth", "local_user"):
            return user
        return real_get(*keys, **kw)
    monkeypatch.setattr(config, "get", get)
    context.set_embedder(emb)
    from kb.api import ratelimit
    from kb.api.app import create_app
    ratelimit.reset()                     # every test starts with a fresh one-minute window (one shared caller key)
    return TestClient(create_app())


def pytest_collection_modifyitems(config, items):
    """Browser tests (marker web, D-037 item 5) run only when asked for: pytest -m web."""
    if "web" in (config.getoption("markexpr") or ""):
        return
    skip = pytest.mark.skip(reason="browser test: run with pytest -m web")
    for item in items:
        if "web" in item.keywords:
            item.add_marker(skip)
