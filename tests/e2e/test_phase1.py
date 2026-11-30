"""Phase 1 end-to-end (plan 1.15 E2E, D-012 crash tests)."""
import json
import random
import subprocess

import pytest

from kb.embed.fake import FakeEmbedder
from kb.schema import registry
from kb.store import events as events_mod
from kb.store import files, git, links, names, nodes
from kb.store.commit import commit
from kb.store.layout import KnowledgePaths
from kb.store.rebuild import rebuild
from kb.store.users import init_user
from kb.store.vectors import EntityVectors
from tests.conftest import NOW, cs, ent, event, link, prov

TYPES = {"person": ["knows"], "organization": [], "group": [], "place": []}


def _fixture(seed: int = 7):
    rnd = random.Random(seed)
    ents = {t: [ent(t, f"{t}-{i:03d}") for i in range(30)] for t in TYPES}
    me = ent("person", "Me", aliases=["me", "I"])
    people, orgs, groups, places = ents["person"], ents["organization"], ents["group"], ents["place"]
    ls = []
    for _ in range(500):
        kind = rnd.choice(["knows", "works_at", "member_of", "lives_in"])
        a = rnd.choice(people)
        b = {"knows": people, "works_at": orgs, "member_of": groups, "lives_in": places}[kind]
        b = rnd.choice([x for x in b if x.id != a.id])
        kw = {}
        if rnd.random() < 0.3:
            kw["valid_from"] = f"20{rnd.randint(18, 25)}-{rnd.randint(1, 12):02d}"
        ls.append(link(a, kind, b, **kw))
    me_links = [link(me, "part_of", rnd.choice(groups + orgs)) for _ in range(5000)]
    evs = [event(f"2026-{rnd.randint(1, 12):02d}-{rnd.randint(1, 28):02d}", me, rnd.choice(people),
                 context_id=rnd.choice(groups).id) for _ in range(2000)]
    return [me, *[e for v in ents.values() for e in v]], ls, me_links, evs


def _seed(emb):
    init_user("u1", embedder=emb)
    all_ents, ls, me_links, evs = _fixture()
    commit(cs(entities_upsert=all_ents, links_upsert=ls, reason="seed graph"), embedder=emb)
    commit(cs(links_upsert=me_links, reason="seed me"), embedder=emb)
    commit(cs(events_append=evs, reason="seed events"), embedder=emb)
    return KnowledgePaths.for_user("u1"), all_ents, ls, me_links, evs


def _link_copies_agree(kp):
    copies = {}
    for p in nodes.iter_node_paths(kp):
        e = nodes._read(p)
        for l in e.links:
            copies.setdefault(l.id, []).append((e.id, json.dumps(l.model_dump(mode="json"), sort_keys=True)))
    bad = [lid for lid, cs_ in copies.items() if len({c for _, c in cs_}) > 1 or
           {eid for eid, _ in cs_} != {json.loads(cs_[0][1])["from_id"], json.loads(cs_[0][1])["to_id"]}]
    return bad, len(copies)


def _derived_snapshot(kp, emb):
    out = {}
    for p in sorted(kp.indexes.rglob("*.json")):
        if "vectors" not in p.parts:
            out[str(p.relative_to(kp.root))] = json.loads(p.read_text())
    out["vectors"] = EntityVectors(kp.vectors, emb.model_name, emb.dimensions).digest()
    return out


@pytest.fixture(scope="module")
def emb():
    return FakeEmbedder(384)


def test_phase1_end_to_end(emb, tmp_path):
    kp, all_ents, ls, me_links, evs = _seed(emb)
    me = all_ents[0]

    # 2. read back every node; links on both ends
    for e in all_ents:
        assert nodes.load_node(kp, e.id).name == e.name
    me_loaded = nodes.load_node(kp, me.id)
    assert len(me_loaded.links) == 5000
    raw = json.loads(kp.node_path("person", me.id).read_text())
    assert raw["links_external"] is True and raw["link_counts"] == {"part_of": 5000}
    bad, total = _link_copies_agree(kp)
    assert bad == [] and total == 5500
    assert sum(len(events_mod.read_month(kp, 2026, m)) for m in range(1, 13)) == 2000
    m = json.loads(kp.manifest.read_text())
    assert m["counts"]["links"] == 5500 and m["counts"]["events"] == 2000 and m["counts"]["person"] == 31
    assert names.lookup(kp, "me")[0].id == me.id
    assert nodes.page(kp, me_loaded).count("\n- ") <= 52                    # page capped (D-025)
    assert not list(kp.entities.glob("*/**/*.md"))                           # pages are not stored (D-051)

    # 5. git: one commit per commit set plus init
    assert [c["message"] for c in git.log(kp.root, 10)] == ["user: seed events", "user: seed me",
                                                             "user: seed graph", "init user"]

    # 4. rebuild twice → equivalent derived content
    r1 = rebuild("u1", embedder=emb)
    assert r1.repairs == [] and r1.invalid == [] and r1.sidecars_removed == 0
    snap1 = _derived_snapshot(kp, emb)
    rebuild("u1", embedder=emb)
    assert _derived_snapshot(kp, emb) == snap1
    assert json.loads(kp.manifest.read_text())["counts"] == m["counts"]

    # 6. export → clone → identical truth files
    bundle = git.bundle(kp.root, tmp_path / "u1.bundle")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(bundle), str(clone)], check=True)
    tracked = subprocess.run(["git", "-C", str(kp.root), "ls-files"], capture_output=True, text=True).stdout.split()
    assert tracked and all((clone / f).read_bytes() == (kp.root / f).read_bytes() for f in tracked)


@pytest.mark.parametrize("point", ["after_temp", "mid_replace", "after_replace"])
def test_crash_mid_commit_is_repaired(emb, point):
    init_user("u1", embedder=emb)
    kp = KnowledgePaths.for_user("u1")
    people = [ent("person", f"p{i:02d}") for i in range(12)]
    org = ent("organization", "Acme")
    ls = [link(p, "works_at", org) for p in people]
    commit(cs(entities_upsert=[*people, org], links_upsert=ls), embedder=emb)
    commits_before = git.count(kp.root)

    closing = [links.close(l, "2026-07", prov()) for l in ls]
    with pytest.raises(files.SimulatedCrash):
        commit(cs(links_upsert=closing, reason="close all"), embedder=emb, fail_at=point)

    report = rebuild("u1", embedder=emb, verify_only=True)
    assert report.invalid == []
    if point == "after_temp":
        assert report.removed_temps and not report.repairs
    if point == "mid_replace":
        assert report.repairs                                 # half-swapped link copies were repaired
    bad, _ = _link_copies_agree(kp)
    assert bad == []                                          # no object is half-written
    for p in people:                                          # every node still parses
        nodes.load_node(kp, p.id)
    assert not list(kp.root.rglob("*.tmp.*"))
    rebuild("u1", embedder=emb)                               # full rebuild makes derived files consistent
    assert {e.id for e in names.lookup(kp, "acme")} == {org.id}
    assert git.count(kp.root) > commits_before


def test_switch_embedding_model_via_rebuild(emb):
    from kb.embed.base import EmbeddingModelMismatch
    init_user("u1", embedder=emb)
    commit(cs(entities_upsert=[ent("person", "Dev")]), embedder=emb)
    other = FakeEmbedder(256, "fake-256")
    with pytest.raises(EmbeddingModelMismatch):
        commit(cs(entities_upsert=[ent("person", "Sam")]), embedder=other)
    rebuild("u1", embedder=other)
    commit(cs(entities_upsert=[ent("person", "Sam")]), embedder=other)
    kp = KnowledgePaths.for_user("u1")
    assert json.loads(kp.manifest.read_text())["embedding_model"] == "fake-256"
    assert len(EntityVectors(kp.vectors, "fake-256", 256).store.rows("person")) == 2
