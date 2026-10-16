import pytest
from fastapi.testclient import TestClient

from kb import config
from kb.services import context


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
    from kb.api.app import create_app
    return TestClient(create_app())
