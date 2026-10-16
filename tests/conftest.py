import pytest

from kb import timeutil
from kb.embed.fake import FakeEmbedder
from kb.ids import uuid7
from kb.schema.models import Entity, Event, Link, Provenance


@pytest.fixture(autouse=True)
def users_root(tmp_path, monkeypatch):
    root = tmp_path / "users"
    monkeypatch.setenv("KB_USERS_ROOT", str(root))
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
                to_type=b.type, recorded_at=NOW, provenance=[prov()], **kw)


def event(occurred_on, *participants, kind="encounter", **kw):
    return Event(id=uuid7(), kind=kind, occurred_on=occurred_on, participants=[p.id for p in participants],
                 provenance=prov(), **kw)


def cs(user="u1", **kw):
    from kb.store.commit import CommitSet
    return CommitSet(user_id=user, reason=kw.pop("reason", "test"), by=kw.pop("by", "user"), **kw)
