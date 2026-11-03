"""Phase 1 unit tests (plan 1.15, adjusted for D-019 / D-025)."""
import json
import os
import subprocess
import threading
import time
from datetime import date, timedelta

import pytest

from kb import timeutil
from kb.embed.base import EmbeddingModelMismatch
from kb.ids import uuid7
from kb.schema import registry
from kb.schema.models import (Answer, Entity, IdentityLink, KnowledgeManifest, Proposal, Source, Status, dump)
from kb.store import events as events_mod
from kb.store import feed as feed_mod
from kb.store import files, git, links, names, nodes
from kb.store.commit import CommitValidationError, commit
from kb.store.layout import KnowledgePaths
from kb.store.vectors import EntityVectors
from tests.conftest import NOW, cs, ent, event, link, prov


# ---------------------------------------------------------------- models and schema
def test_models_roundtrip():
    a, b = ent("person", "Dev", aliases=["Devin"]), ent("organization", "Rail Co")
    objs = [a, link(a, "works_at", b, valid_from="2026-07", attributes={"role": "driver"}),
            event("2026-08-11", a, b), prov(evidence="x"),
            Proposal(id=uuid7(), kind="extraction", source_ids=[uuid7()], created_at=NOW),
            Answer(id=uuid7(), question="q", text="t", created_at=NOW),
            IdentityLink(id=uuid7(), a_id=a.id, b_id=b.id, relation="same_as", confidence=0.5, status="suspected",
                         reason="r", created_at=NOW)]
    for o in objs:
        again = type(o).model_validate(json.loads(json.dumps(dump(o))))
        assert dump(again) == dump(o)


def test_naive_timestamps_rejected():
    from datetime import datetime
    with pytest.raises(ValueError):
        ent("person", "x", created_at=datetime(2026, 1, 1))


def test_schema_merge_and_validate():
    base = registry.load_base()
    ext = registry.Schema.from_dict({"version": "1", "base_version": base.version,
                                     "entity_types": {"vehicle": {"attributes": {"plate": "string"}}},
                                     "link_types": {"drives": {"from": ["person"], "to": ["vehicle"]}}})
    m = registry.merge(base, ext)
    assert "vehicle" in m.entity_types and m.schema_version == f"{base.version}+1"
    e, warnings = registry.validate_entity(ent("person", "Dev", attributes={"job": "x", "shoe": 9}), m)
    assert e.attributes == {"job": "x"} and e.free_attributes == {"shoe": 9} and warnings
    a, b = ent("person", "a"), ent("person", "b")
    with pytest.raises(registry.SchemaError):
        registry.validate_link(link(a, "works_at", b), m)          # works_at needs an organization
    with pytest.raises(registry.SchemaError):
        registry.validate_entity(ent("spaceship", "x"), m)
    w = registry.merge(base, registry.Schema.from_dict({"version": "1", "link_types": {
        "works_at": {"from": ["group"], "to": ["organization"]}}}))      # same name as the base: a widening (Phase 10)
    assert w.link_types["works_at"]["from"] == ["person", "group"]


def test_unclassified_link_endpoints():
    m = registry.merge(registry.load_base(), registry.Schema(version="0"))
    u, p, o = ent("unclassified", "thing"), ent("person", "p"), ent("organization", "o")
    registry.validate_link(link(u, "part_of", o), m)                # part_of is "*" → "*"
    with pytest.raises(registry.SchemaError):
        registry.validate_link(link(p, "knows", u), m)
    with pytest.raises(registry.SchemaError):
        registry.merge(registry.load_base(), registry.Schema.from_dict(
            {"version": "1", "entity_types": {"unclassified": {"attributes": {"x": "string"}}}}))


def test_attribute_coercion():
    m = registry.merge(registry.load_base(), registry.Schema(version="0"))
    e, _ = registry.validate_entity(ent("step", "s", attributes={"order": "3"}), m)
    assert e.attributes["order"] == 3
    with pytest.raises(registry.SchemaError):
        registry.validate_entity(ent("event", "e", attributes={"date": "June"}), m)


# ---------------------------------------------------------------- dates, ids, links
def test_partial_date_ordering():
    assert timeutil.period_start("2026") == date(2026, 1, 1) and timeutil.period_end("2026") == date(2026, 12, 31)
    assert timeutil.period_end("2024-02") == date(2024, 2, 29)
    assert sorted(["2026-07-01", "2026-07", "2026"], key=timeutil.sort_key) == ["2026", "2026-07", "2026-07-01"]
    a, b = ent("person", "a"), ent("organization", "b")
    ended = link(a, "works_at", b, valid_to="2026-07")
    started = link(a, "works_at", b, valid_from="2026-07")
    assert links.is_current(ended, date(2026, 7, 31)) and not links.is_current(ended, date(2026, 8, 1))
    assert not links.is_current(started, date(2026, 6, 30)) and links.is_current(started, date(2026, 7, 1))
    year = link(a, "works_at", b, valid_from="2025", valid_to="2025")
    assert links.is_current(year, date(2025, 12, 31)) and not links.is_current(year, date(2026, 1, 1))


def test_link_helpers_believed_and_retract():
    a, b = ent("person", "a"), ent("organization", "b")
    l = link(a, "works_at", b)
    r = links.retract(l, NOW + timedelta(days=1), prov())
    assert r.status == Status.retracted and not links.is_current(r)
    assert links.is_believed(r, NOW + timedelta(hours=1)) and not links.is_believed(r, NOW + timedelta(days=2))
    assert links.close(l, "2026-01", prov()).valid_to == "2026-01" and len(links.close(l, "2026", prov()).provenance) == 2


def test_uuid7_ordered_and_versioned():
    ids = [uuid7() for _ in range(2000)]
    assert ids == sorted(ids) and len(set(ids)) == 2000
    assert all(i[14] == "7" and i[19] in "89ab" for i in ids)


# ---------------------------------------------------------------- files and locks
def test_atomic_write_crash(tmp_path):
    p = tmp_path / "a.json"
    files.write_json(p, {"v": 1})
    sw = files.StagedWrites()
    sw.add_json(p, {"v": 2})
    with pytest.raises(files.SimulatedCrash):
        sw.run(fail_at="after_temp")
    assert json.loads(p.read_text()) == {"v": 1}                   # original intact
    assert files.remove_orphan_temps(tmp_path)                       # temp left behind is found and removed
    assert not list(tmp_path.glob("*.tmp.*"))


def test_lock_timeout(tmp_path):
    held = threading.Event()
    release = threading.Event()

    def holder():
        with files.UserLock(tmp_path, timeout=5):
            held.set()
            release.wait(5)
    t = threading.Thread(target=holder)
    t.start()
    held.wait(5)
    # flock locks are per open file description, so a second open in this process conflicts too
    with pytest.raises(files.LockTimeout):
        with files.UserLock(tmp_path, timeout=0.2):
            pass
    release.set()
    t.join()
    with files.UserLock(tmp_path, timeout=1):
        pass


def test_jsonl_torn_line_ignored(tmp_path):
    p = tmp_path / "f.jsonl"
    files.append_jsonl(p, {"a": 1})
    with open(p, "a") as f:
        f.write('{"a": 2')                                          # crash mid-line
    assert list(files.read_jsonl(p)) == [{"a": 1}]
    assert files.last_jsonl(p) == {"a": 1}


# ---------------------------------------------------------------- commit: links, merges, externalization
def test_link_both_ends(user, kp, emb):
    a, b = ent("person", "Dev"), ent("organization", "Freight")
    l = link(a, "works_at", b)
    commit(cs(entities_upsert=[a, b], links_upsert=[l]), embedder=emb)
    assert [x.id for x in nodes.load_node(kp, a.id).links] == [l.id]
    assert [x.id for x in nodes.load_node(kp, b.id).links] == [l.id]
    closed = links.close(l, "2026-07", prov())
    commit(cs(links_upsert=[closed]), embedder=emb)
    assert nodes.load_node(kp, a.id).links[0].valid_to == "2026-07"
    assert nodes.load_node(kp, b.id).links[0].valid_to == "2026-07"


def test_commit_rejects_invalid_set_without_writing(user, kp, emb):
    a, b = ent("person", "Dev"), ent("person", "Sam")
    bad = link(a, "works_at", b)                                     # person → person not allowed
    with pytest.raises(CommitValidationError):
        commit(cs(entities_upsert=[a, b], links_upsert=[bad]), embedder=emb)
    assert not list(kp.entities.glob("*/*.json"))
    assert git.count(kp.root) == 1                                   # only "init user"


def test_link_to_missing_entity_rejected(user, emb):
    a = ent("person", "Dev")
    ghost = ent("organization", "Ghost")
    with pytest.raises(CommitValidationError):
        commit(cs(entities_upsert=[a], links_upsert=[link(a, "works_at", ghost)]), embedder=emb)


def test_entities_upsert_keeps_existing_links(user, kp, emb):
    a, b = ent("person", "Dev"), ent("organization", "Freight")
    commit(cs(entities_upsert=[a, b], links_upsert=[link(a, "works_at", b)]), embedder=emb)
    renamed = a.model_copy(update={"name": "Dev Patel", "aliases": ["Dev"]})
    commit(cs(entities_upsert=[renamed]), embedder=emb)
    e = nodes.load_node(kp, a.id)
    assert e.name == "Dev Patel" and len(e.links) == 1


def test_merged_into_requires_tombstone():
    a = ent("person", "a")
    with pytest.raises(ValueError):
        ent("person", "b", merged_into=a.id)
    with pytest.raises(ValueError):
        Entity.model_validate({**dump(a), "tombstone": True, "merged_into": a.id})


def test_follow_merges_chain_and_cycle(user, kp, emb):
    a, b, c = ent("person", "a"), ent("person", "b"), ent("person", "c")
    commit(cs(entities_upsert=[a, b, c]), embedder=emb)
    commit(cs(entities_upsert=[a.model_copy(update={"tombstone": True, "merged_into": b.id}),
                               b.model_copy(update={"tombstone": True, "merged_into": c.id})]), embedder=emb)
    assert nodes.load_node(kp, a.id).id == c.id
    assert nodes.load_node(kp, a.id, follow_merges=False).id == a.id
    commit(cs(entities_upsert=[c.model_copy(update={"tombstone": True, "merged_into": a.id})]), embedder=emb)
    with pytest.raises(nodes.MergeCycle):
        nodes.load_node(kp, a.id)


def test_links_externalize(user, kp, emb, monkeypatch):
    from kb import config
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: 5 if k == ("storage", "inline_links_max") else real_get(*k, **kw))
    me = ent("person", "Me")
    others = [ent("person", f"p{i}") for i in range(8)]
    ls = [link(me, "knows", o) for o in others]
    commit(cs(entities_upsert=[me, *others], links_upsert=ls), embedder=emb)
    raw = json.loads(kp.node_path("person", me.id).read_text())
    assert raw["links_external"] is True and raw["links"] == [] and raw["link_counts"] == {"knows": 8}
    assert len(nodes.load_node(kp, me.id).links) == 8
    assert kp.links_path("person", me.id).exists()


# ---------------------------------------------------------------- events
def test_events_partitioning(user, kp, emb):
    a, b = ent("person", "a"), ent("person", "b")
    commit(cs(entities_upsert=[a, b], events_append=[event("2026-10-03", a, b), event("2026", a, b),
                                                      event("2026-09", a, b)]), embedder=emb)
    assert len(events_mod.read_month(kp, 2026, 10)) == 1
    assert (kp.events_root() / "2026" / "00.jsonl").exists() and (kp.events_root() / "2026" / "09.jsonl").exists()
    proc = ent("process", "nightly load")
    commit(cs(entities_upsert=[proc], events_append=[event("2026-10-04", proc, kind="run")]), embedder=emb)
    assert len(events_mod.read_month(kp, 2026, 10, "run")) == 1 and (kp.root / "runs" / "2026" / "10.jsonl").exists()
    s = events_mod.build_summary(kp, "2026")
    assert s[a.id][0].count == 3 and s[a.id][0].first == "2026" and s[a.id][0].last == "2026-10-03"


# ---------------------------------------------------------------- name index
def test_names(user, kp, emb):
    dev = ent("person", "Dev", aliases=["Devin"])
    devenv = ent("process", "dev")
    sam1, sam2 = ent("person", "Sam"), ent("person", "Sam")
    tbl = ent("table", "main.revenue.agg_reward_metrics_cpid_v1")
    zoe = ent("person", "Zoë O'Brien")
    long = ent("document", "x" * 300)
    commit(cs(entities_upsert=[dev, devenv, sam1, sam2, tbl, zoe, long]), embedder=emb)
    assert {e.id for e in names.lookup(kp, "DEV ")} == {dev.id, devenv.id}           # shared name, two types
    assert [e.id for e in names.lookup(kp, "dev", {"person"})] == [dev.id]
    assert {e.id for e in names.lookup(kp, "sam")} == {sam1.id, sam2.id}             # ambiguous kept together
    assert [e.id for e in names.lookup(kp, "agg_reward_metrics_cpid_v1")] == [tbl.id]  # dotted last segment
    assert names.lookup(kp, "devin")[0].via == "alias"
    assert names.lookup(kp, "zoë o'brien")[0].id == zoe.id and names.lookup(kp, "x" * 300)
    assert "devin" in names.prefix(kp, "dev")
    assert names.fuzzy(kp, "devn")[0][0].id == dev.id
    # type preference with fallback
    assert names.find_by_name(kp, "agg_reward_metrics_cpid_v1", "metric")[0][1] == 90.0
    assert names.find_by_name(kp, "dev", "person")[0] == (dev.id, 100.0, "exact")
    # rename, tombstone
    commit(cs(entities_upsert=[dev.model_copy(update={"name": "Devon", "aliases": []})]), embedder=emb)
    assert [e.id for e in names.lookup(kp, "dev")] == [devenv.id] and names.lookup(kp, "devon")[0].id == dev.id
    assert not names.lookup(kp, "devin")
    commit(cs(entities_upsert=[sam2.model_copy(update={"tombstone": True, "merged_into": sam1.id})]), embedder=emb)
    assert [e.id for e in names.lookup(kp, "sam")] == [sam1.id]
    # every bucket file name is safe
    assert all(set(p.stem) <= set("abcdefghijklmnopqrstuvwxyz0123456789_") for p in kp.names.glob("*.json"))


def test_names_bucket_split(user, kp, emb, monkeypatch):
    from kb import config
    from kb.store.rebuild import rebuild
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, **kw: 3 if k == ("storage", "names_bucket_max") else real_get(*k, **kw))
    people = [ent("person", f"de{c}") for c in "abcdef"]
    commit(cs(entities_upsert=people), embedder=emb)
    rebuild("u1", embedder=emb)
    split = json.loads(kp.manifest.read_text())["split_name_buckets"]
    assert split == ["de"] and (kp.names / "dea.json").exists() and not (kp.names / "de.json").exists()
    assert names.lookup(kp, "dec", split=split)[0].id == people[2].id


# ---------------------------------------------------------------- vectors
def test_vectors_roundtrip(user, kp, emb):
    a, b = ent("person", "Dev"), ent("organization", "Rail Company")
    commit(cs(entities_upsert=[a, b]), embedder=emb)
    vec = EntityVectors(kp.vectors, emb.model_name, emb.dimensions)
    text = nodes.vector_text(nodes.load_node(kp, b.id), {})
    assert vec.search(emb.embed([text])[0], 1)[0][1] == b.id
    with pytest.raises(EmbeddingModelMismatch):
        EntityVectors(kp.vectors, "other-model", 384)
    from kb.content.store import vectors as content_vectors
    from kb.content.layout import ContentPaths
    with pytest.raises(EmbeddingModelMismatch):
        from kb.embed.fake import FakeEmbedder
        content_vectors(ContentPaths.for_user("u1"), FakeEmbedder(384, "other"))


def test_reembed_only_when_its_text_changes(user, kp, emb):
    calls = []

    class Counting(type(emb)):
        def embed(self, texts):
            calls.append(len(texts))
            return super().embed(texts)
    e2 = Counting(384)
    a, b = ent("person", "Dev"), ent("person", "Sam")
    commit(cs(entities_upsert=[a, b]), embedder=e2)
    calls.clear()
    commit(cs(entities_upsert=[a.model_copy(update={"free_attributes": {"job": "dentist"}})]), embedder=e2)
    assert calls == [1]                                              # a new detail: embedded again
    calls.clear()
    hub, others = ent("person", "Me"), [ent("person", f"Friend {i:02d}") for i in range(60)]
    commit(cs(entities_upsert=[hub, *others], links_upsert=[link(hub, "knows", o) for o in others[:55]]),
           embedder=e2)
    calls.clear()
    commit(cs(links_upsert=[link(hub, "knows", others[59])]), embedder=e2)    # a busy entry's 56th friend
    assert calls == [1]                                              # only the new friend, not the busy entry


# ---------------------------------------------------------------- feed and git
def test_feed_seq_monotonic(user, kp, emb):
    a, b = ent("person", "a"), ent("person", "b")
    commit(cs(entities_upsert=[a]), embedder=emb)
    commit(cs(entities_upsert=[b], links_upsert=[link(a, "knows", b)]), embedder=emb)
    seqs = [e.seq for e in feed_mod.read_feed(kp.feed)]
    assert seqs == list(range(1, len(seqs) + 1)) and len(seqs) == 3
    assert {e.op for e in feed_mod.read_feed(kp.feed)} == {"entity.created", "link.created"}


def test_feed_op_enum():
    with pytest.raises(ValueError):
        feed_mod.FeedEntry(ts=NOW, op="entity.exploded", by="user")


def test_git_commit_per_commitset(user, kp, emb):
    for i in range(3):
        commit(cs(entities_upsert=[ent("person", f"p{i}")], reason=f"r{i}"), embedder=emb)
    log = git.log(kp.root, 10)
    assert [c["message"] for c in log] == ["user: r2", "user: r1", "user: r0", "init user"]
    status = subprocess.run(["git", "-C", str(kp.root), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == ""                               # nothing left uncommitted
    assert "indexes/" in (kp.root / ".gitignore").read_text()


def test_records_written(user, kp, emb):
    p = Proposal(id=uuid7(), kind="extraction", source_ids=[uuid7()], created_at=NOW)
    commit(cs(proposals_update=[p]), embedder=emb)
    path = kp.record_path("proposals", p.id)
    assert path.parent.name == p.id[-2:]                             # one of 256 groups (D-039 item 2)
    assert Proposal.model_validate_json(path.read_text()).id == p.id


def test_records_written_before_groups_are_moved(user, kp, emb):
    """D-039 item 2: a proposal or answer from before the groups is moved when updated, the rest by rebuild."""
    from kb.services import context, review
    from kb.store.rebuild import rebuild
    old = [Proposal(id=uuid7(), kind="extraction", source_ids=[uuid7()], created_at=NOW) for _ in range(3)]
    ans = Answer(id=uuid7(), question="q?", text="a", created_at=NOW)
    for x, kind in [*((p, "proposals") for p in old), (ans, "answers")]:
        files.write_json(kp.record_dir(kind) / f"{x.id}.json", x)
    git.commit(kp.root, "before the groups")
    c = context.ctx(user)
    assert review.load_proposal(c, old[0].id).id == old[0].id        # still found where it was
    assert len(review._all_proposals(c)) == 3
    commit(cs(proposals_update=[old[0].model_copy(update={"status": "rejected"})]), embedder=emb)
    assert not (kp.record_dir("proposals") / f"{old[0].id}.json").exists()
    assert review.load_proposal(c, old[0].id).status == "rejected"
    assert len(review._all_proposals(c)) == 3                       # moved, not copied
    report = rebuild(user, embedder=emb)
    assert report.records_grouped == 3
    assert not list(kp.record_dir("proposals").glob("*.json")) and not list(kp.record_dir("answers").glob("*.json"))
    assert kp.record_path("answers", ans.id).exists() and len(review._all_proposals(c)) == 3
    status = subprocess.run(["git", "-C", str(kp.root), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == ""                               # the moves are in the history


def test_schema_update_through_commit(user, kp, emb):
    base = registry.load_base()
    ext = {"version": "1", "base_version": base.version, "entity_types": {"vehicle": {"attributes": {"plate": "string"}}}}
    commit(cs(schema_update=ext, reason="schema"), embedder=emb)
    commit(cs(entities_upsert=[ent("vehicle", "Van", attributes={"plate": "AB1"})]), embedder=emb)
    assert KnowledgeManifest.model_validate_json(kp.manifest.read_text()).schema_version == f"{base.version}+1"
    with pytest.raises(CommitValidationError):
        commit(cs(schema_update={"version": "2", "entity_types": {"unclassified": {}}}), embedder=emb)


# ---------------------------------------------------------------- content area
def _src(**kw):
    return Source(id=kw.pop("id", None) or uuid7(), tier=kw.pop("tier", "inbox"), channel=kw.pop("channel", "email"),
                  received_at=NOW, text=kw.pop("text", "Dev mentioned his daughter Mia.\nSee you Thursday."),
                  hash="", **kw)


def test_content_tiers_and_index(user, emb):
    from kb.content import sources
    from kb.content.layout import ContentPaths
    from kb.content.store import ContentCommitSet, commit_content
    cp = ContentPaths.for_user("u1")
    s = _src()
    commit_content(ContentCommitSet(user_id="u1", reason="capture", by="user", sources_put=[s]), embedder=emb)
    assert (cp.inbox / f"{s.id}.json").exists()
    staged = sources.load(cp, s.id).model_copy(update={"tier": "staged"})
    commit_content(ContentCommitSet(user_id="u1", reason="triage", by="job", sources_put=[staged]), embedder=emb)
    assert not (cp.inbox / f"{s.id}.json").exists() and (cp.staged / f"{s.id}.json").exists()
    arch = sources.load(cp, s.id).model_copy(update={"tier": "archive"})
    commit_content(ContentCommitSet(user_id="u1", reason="archive", by="job", sources_put=[arch]), embedder=emb)
    p = sources.locate(cp, s.id)
    assert p.suffix == ".zst" and "/email/" in str(p) and sources.load(cp, s.id).chunks
    assert sources.by_hash(cp, sources.load(cp, s.id).hash) == s.id
    ops = [e.op for e in feed_mod.read_feed(cp.feed)]
    assert ops == ["source.created", "source.moved", "source.archived"]
    assert json.loads(cp.manifest.read_text())["tiers"] == {"archive": 1}
    noise = _src(tier="archive", noise=True, text="lol")
    commit_content(ContentCommitSet(user_id="u1", reason="noise", by="job", sources_put=[noise]), embedder=emb)
    assert "/noise/" in str(sources.locate(cp, noise.id))


def test_archive_is_append_only(user, emb):
    from kb.content.store import ArchiveConflict, ContentCommitSet, commit_content
    s = _src(tier="archive")
    commit_content(ContentCommitSet(user_id="u1", reason="a", by="job", sources_put=[s]), embedder=emb)
    with pytest.raises(ArchiveConflict):
        commit_content(ContentCommitSet(user_id="u1", reason="a", by="job",
                                        sources_put=[s.model_copy(update={"text": "changed"})]), embedder=emb)


def test_content_not_in_git(user, kp, emb):
    from kb.content.store import ContentCommitSet, commit_content
    commit_content(ContentCommitSet(user_id="u1", reason="c", by="user", sources_put=[_src()]), embedder=emb)
    assert git.count(kp.root) == 1
    assert not (kp.root.parent / "content" / ".git").exists()


def test_entries_index(user, kp, emb, monkeypatch):
    """D-039 item 3: listing entries reads one small index kept by every commit, not every entry file."""
    from kb.services import overview
    from kb.store import entries
    from kb.store.rebuild import rebuild
    dev, acme = ent("person", "Dev Patel", aliases=["Dev"]), ent("organization", "Acme Labs")
    commit(cs(entities_upsert=[dev, acme], links_upsert=[link(dev, "works_at", acme)]), embedder=emb)
    assert entries.read(kp)[dev.id]["facts"] == 1
    with monkeypatch.context() as m:
        m.setattr(nodes, "_read", lambda p: pytest.fail("listing opened an entry file"))
        out = overview.list_nodes(user, q="dev")
    assert [r.name for r in out.nodes] == ["Dev Patel"] and out.by_type["organization"] == 1
    renamed = dev.model_copy(update={"name": "Devika Patel", "updated_at": NOW + timedelta(minutes=1)})
    commit(cs(entities_upsert=[renamed, acme.model_copy(update={"tombstone": True})]), embedder=emb)
    out = overview.list_nodes(user)
    assert [r.name for r in out.nodes if r.type == "person"][0] == "Devika Patel"
    assert acme.id not in {r.id for r in out.nodes}
    entries.path(kp).unlink()                                         # derived: built again when missing
    assert set(entries.read(kp)) == {r.id for r in out.nodes}
    rebuild(user, embedder=emb)
    assert set(entries.read(kp)) == {r.id for r in out.nodes}


def test_feed_in_pieces(user, kp, emb, monkeypatch):
    """D-039 item 5: the knowledge feed is a folder of ~1 MB pieces, so a commit touches only the newest; a feed.jsonl
    from before becomes the first piece on the next append, in the same commit."""
    from kb import config
    a = ent("person", "Ana Kim")
    commit(cs(entities_upsert=[a]), embedder=emb)
    first = sorted(kp.feed.glob("*.jsonl"))
    legacy = kp.feed.with_suffix(".jsonl")                          # as written before the pieces
    files.move_atomic(first[0], legacy)
    git.commit(kp.root, "feed as one file")
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda *k, default=None: 200 if k == ("storage", "feed_piece_bytes")
                        else real_get(*k, default=default))
    for i in range(6):
        commit(cs(entities_upsert=[a.model_copy(update={"summary": f"s{i}"})], reason=f"r{i}"), embedder=emb)
    assert not legacy.exists()
    pieces = sorted(kp.feed.glob("*.jsonl"))
    assert len(pieces) > 2 and pieces[0].name == "000000000001.jsonl"
    seqs = [e.seq for e in feed_mod.read_feed(kp.feed)]
    assert seqs == list(range(1, len(seqs) + 1))
    assert [e.seq for e in feed_mod.read_feed(kp.feed, since_seq=4)] == seqs[4:]
    assert feed_mod.last_seq(kp.feed) == seqs[-1]
    status = subprocess.run(["git", "-C", str(kp.root), "status", "--porcelain"], capture_output=True, text=True)
    assert status.stdout.strip() == ""
