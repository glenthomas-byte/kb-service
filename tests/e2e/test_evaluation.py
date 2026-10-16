"""The evaluation answers are reachable by tool composition (scripted, no AI): guards the fixture and the tools."""
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kb.embed.fake import FakeEmbedder
from kb.services import context
from kb.store.users import init_user
from tests.mcp import fixture


@pytest.fixture
def client(monkeypatch):
    emb = FakeEmbedder(384)
    context.set_embedder(emb)
    monkeypatch.setenv("KB_AUTH_MODE", "local")
    monkeypatch.setenv("KB_LOCAL_USER", "eval")
    init_user("eval", embedder=emb)
    fixture.build("eval", emb)
    from kb.api.app import create_app
    return TestClient(create_app())


def _id(c, name, type_=None):
    return c.get("/api/find", params={"name": name, **({"type": type_} if type_ else {})}).json()["matches"][0]["id"]


def _node(c, i, **kw):
    return c.get(f"/api/nodes/{i}", params=kw).json()["entity"]


def _other(c, l, me):
    return _node(c, l["to_id"] if l["from_id"] == me else l["from_id"])


def test_answers_reachable(client):
    c = client
    qa = [(q.findtext("question"), q.findtext("answer")) for q in
          ET.parse(Path(__file__).parents[1] / "mcp" / "evaluation.xml").getroot()]
    got = []
    priya = _id(c, "Priya Raman")
    summit = next(_other(c, l, priya) for l in _node(c, priya)["links"] if l["type"] == "member_of")
    org = next(_other(c, l, summit["id"]) for l in summit["links"] if l["type"] == "part_of")
    got.append(f"{org['name']}, {summit['attributes']['date'][:4]}")
    dev = _id(c, "Dev", "person")
    league = next(l["to_id"] for l in _node(c, dev)["links"] if l["type"] == "member_of")
    got.append(str(sum(1 for l in _node(c, league)["links"] if l["type"] == "member_of" and l["from_id"] != dev)))
    from kb.store.links import is_current
    from kb.schema.models import Link
    from datetime import date
    june = [l for l in _node(c, dev, include_closed_links=True)["links"]
            if l["type"] == "works_at" and is_current(Link.model_validate(l), date(2026, 6, 15))]
    got.append(_other(c, june[0], dev)["name"])
    dec = [l for l in _node(c, priya, include_closed_links=True)["links"]
           if l["type"] == "works_at" and is_current(Link.model_validate(l), date(2026, 12, 1))]
    got.append(_other(c, dec[0], priya)["name"])
    loom = _id(c, "Loomwork")
    got.append(next(_other(c, l, loom)["name"] for l in _node(c, loom)["links"] if l["attributes"].get("role") == "cofounder"))
    dana = _id(c, "Dana Whitfield")
    got.append(next(l["attributes"]["title"] for l in _node(c, dana)["links"] if l["type"] == "works_at"))
    got.append(next(l["attributes"]["how"] for l in _node(c, priya)["links"] if l["type"] == "knows"))
    me = _id(c, "me")
    sister = next(_other(c, l, me) for l in _node(c, me)["links"] if l["attributes"].get("relation") == "sister")
    got.append(next(_other(c, l, sister["id"])["name"] for l in sister["links"] if l["type"] == "lives_in"))
    members = [l["from_id"] for l in _node(c, league)["links"] if l["type"] == "member_of"]
    got.append(next(_node(c, m)["name"] for m in members if any(l["to_id"] == loom for l in _node(c, m)["links"])))
    got.append(next(_other(c, l, summit["id"])["name"] for l in summit["links"] if l["type"] == "located_in"))
    assert [g.lower() for g in got] == [a.lower() for _, a in qa]
