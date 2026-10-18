"""Rebuild (plan 1.13): regenerate every derived file from truth, per area (D-019); repair truth inconsistencies
left by interrupted writes. `verify_only` repairs and reports but does not regenerate indexes or vectors."""
import json
import shutil
from collections import Counter
from pathlib import Path

from pydantic import BaseModel, Field

from kb import config, timeutil
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.content import text_index as text_mod
from kb.content.layout import ContentPaths
from kb.embed.base import Embedder
from kb.schema import registry
from kb.schema.models import Entity, JobRecord, Link
from kb.store import events as events_mod
from kb.store import feed as feed_mod
from kb.store import files, git, names, nodes
from kb.store import manifest as manifest_mod
from kb.store.commit import _sidecar_hash
from kb.store.layout import KnowledgePaths, user_root
from kb.store.vectors import EntityVectors


class RebuildReport(BaseModel):
    removed_temps: list[str] = Field(default_factory=list)
    repairs: list[str] = Field(default_factory=list)
    invalid: list[str] = Field(default_factory=list)
    sidecars_rewritten: int = 0
    entities: int = 0
    sources: int = 0
    text_documents: int = 0
    mention_entities: int = 0
    split_name_buckets: list[str] = Field(default_factory=list)
    sharded_types: list[str] = Field(default_factory=list)
    git_sha: str | None = None


def rebuild(user_id: str, *, embedder: Embedder, verify_only: bool = False) -> RebuildReport:
    report = RebuildReport()
    kp = KnowledgePaths(user_root(user_id) / "knowledge")
    cp = ContentPaths(user_root(user_id) / "content")
    with files.UserLock(kp.root):
        _knowledge(kp, embedder, verify_only, report)
    with files.UserLock(cp.root):
        _content(cp, embedder, verify_only, report)
        if not verify_only:      # merges and deletions since the beginning, so the mentions index follows them
            mentions_mod.apply_knowledge_feed(cp, list(feed_mod.read_feed(kp.feed)))
    return report


# ---------------------------------------------------------------- knowledge
def _knowledge(kp: KnowledgePaths, embedder: Embedder, verify_only: bool, report: RebuildReport) -> None:
    started = timeutil.now_utc()
    manifest = manifest_mod.load(kp)
    schema = registry.load_merged(kp.root)
    report.removed_temps += [str(p) for p in files.remove_orphan_temps(kp.root)]

    # 2. walk nodes, validate, check link copies agree (repair from the `from` side)
    ents: dict[str, Entity] = {}
    paths: dict[str, Path] = {}
    for p in nodes.iter_node_paths(kp):
        try:
            e = nodes._read(p)
            registry.validate_entity(e, schema)
            ents[e.id] = e
            paths[e.id] = p
        except Exception as ex:
            report.invalid.append(f"{p}: {type(ex).__name__}: {ex}")
    copies: dict[str, dict[str, Link]] = {}           # link id → {entity id: copy}
    for e in ents.values():
        for l in e.links:
            copies.setdefault(l.id, {})[e.id] = l
    changed: set[str] = set()
    for lid, by_ent in copies.items():
        sample = next(iter(by_ent.values()))
        truth = by_ent.get(sample.from_id) or by_ent.get(sample.to_id)
        for end in (truth.from_id, truth.to_id):
            if end not in ents:
                report.repairs.append(f"link {lid}: endpoint {end} missing; copy kept on the other end")
                continue
            cur = by_ent.get(end)
            if cur is None or cur.model_dump() != truth.model_dump():
                e = ents[end]
                e.links = [l for l in e.links if l.id != lid] + [truth]
                changed.add(end)
                report.repairs.append(f"link {lid}: copy on {end} {'added' if cur is None else 'replaced'} from the "
                                      f"{'from' if truth.from_id in by_ent else 'to'} side")

    # 7a. sharding migration (one-way)
    threshold = int(config.get("storage", "shard_nodes_after", default=3000))
    type_counts = Counter(e.type for e in ents.values())
    for t, n in type_counts.items():
        if n > threshold and t not in manifest.sharded_types:
            manifest.sharded_types = sorted([*manifest.sharded_types, t])
            report.sharded_types.append(t)

    # 3 + 7b. rewrite nodes whose truth changed; regenerate every sidecar (externalizes links over the limit)
    names_of = {i: e.name for i, e in ents.items()}
    written: list[Path] = []
    for eid, e in sorted(ents.items()):
        want = nodes.node_files(kp, e, manifest, names_of)
        main = kp.node_path(e.type, e.id, e.type in manifest.sharded_types)
        if main != paths[eid]:                         # moved by sharding: remove the old files
            for old in (paths[eid], paths[eid].with_suffix(".md"), paths[eid].with_name(f"{eid}.links.jsonl")):
                if old.exists():
                    old.unlink()
        for p, data in want.items():
            if not p.exists() or p.read_bytes() != data:
                if eid not in changed and p.suffix == ".md":
                    report.sidecars_rewritten += 1
                files.write_atomic(p, data)
                written.append(p)
    report.entities = len(ents)

    if not verify_only:
        # 4. ids map and name index
        nodes.write_ids(kp, {i: e.type for i, e in ents.items()})
        manifest.split_name_buckets = names.build(kp, ents.values())
        from kb.store import open_proposals
        open_proposals.build(kp)
        report.split_name_buckets = manifest.split_name_buckets
        # 5. event summaries
        summaries = kp.indexes / "summaries"
        if summaries.exists():
            shutil.rmtree(summaries)
        for y in events_mod.years(kp, "encounter"):
            events_mod.write_summary(kp, y)
        # 6. entity vectors from sidecars (rebuild is how the embedding model is changed)
        manifest.embedding_model, manifest.embedding_dimensions = embedder.model_name, embedder.dimensions
        if kp.vectors.exists():
            shutil.rmtree(kp.vectors)
        vec = EntityVectors(kp.vectors, embedder.model_name, embedder.dimensions)
        live = sorted((e for e in ents.values() if not e.tombstone), key=lambda e: e.id)
        texts = [nodes.render_sidecar(e, names_of) for e in live]
        for i in range(0, len(live), 256):
            batch, tb = live[i:i + 256], texts[i:i + 256]
            by_type: dict[str, list] = {}
            for e, t, v in zip(batch, tb, embedder.embed(tb)):
                by_type.setdefault(e.type, []).append((e.id, v, _sidecar_hash(t)))
            for t, rows in by_type.items():
                vec.upsert(t, rows)
        manifest.derived_dirty = False

    # 8. manifest derived counts + job record
    counts = Counter(e.type for e in ents.values() if not e.tombstone)
    counts["links"] = len(copies)
    counts["events"] = events_mod.count(kp, "encounter")
    counts["runs"] = events_mod.count(kp, "run")
    manifest.counts = {k: v for k, v in sorted(counts.items()) if v}
    manifest_mod.add_job(manifest, JobRecord(name="rebuild" + (" --verify" if verify_only else ""),
                                             started_at=started, ended_at=timeutil.now_utc(),
                                             outcome="partial" if report.invalid else "ok",
                                             detail=f"{len(report.repairs)} repairs, {len(report.removed_temps)} temps"))
    manifest_mod.save(kp, manifest)
    # 9. git: commit truth repairs, sidecars, sharding moves and the job record
    report.git_sha = git.commit(kp.root, "job: rebuild" + (" --verify" if verify_only else ""))


# ---------------------------------------------------------------- content
def _content(cp: ContentPaths, embedder: Embedder, verify_only: bool, report: RebuildReport) -> None:
    started = timeutil.now_utc()
    report.removed_temps += [str(p) for p in files.remove_orphan_temps(cp.root)]
    rows, tiers, hot, chunk_rows = [], Counter(), [], []
    mention_lines: dict[str, list[dict]] = {}
    domains: list[str] = []
    if not verify_only:
        text_mod.reset(cp.text_index)
        mentions_mod.reset(cp)
    words, batch = None if verify_only else content_store.text_index(cp), []
    for p, s in src_mod.iter_all(cp):
        rows.append(src_mod.index_row(cp, s, p))
        tiers[s.tier] += 1
        if s.tier in ("inbox", "staged"):
            hot.append(s)
        chunk_rows += [(r, s.id, r.year) for r in content_store.passage_rows(s)]
        if s.classification and s.classification.relevant and s.classification.domain not in domains:
            domains.append(s.classification.domain)
        for eid, line in mentions_mod.lines_for(s).items():
            mention_lines.setdefault(eid, []).append(line)
        if words is not None:
            batch.append(s)
            if len(batch) >= 500:
                report.text_documents += words.put(batch)
                batch = []
    if words is not None and batch:
        report.text_documents += words.put(batch)
    report.sources = len(rows)
    manifest = content_store.load_manifest(cp)
    if not verify_only:
        report.mention_entities = mentions_mod.build(cp, mention_lines)
        manifest.domains = [d for d in domains if d not in ("personal", "business")][:100]
        files.write_atomic(cp.source_index, "".join(
            json.dumps(r, sort_keys=True) + "\n" for r in sorted(rows, key=lambda r: r["id"])).encode())
        src_mod.forget_cache(cp)
        manifest.embedding_model, manifest.embedding_dimensions = embedder.model_name, embedder.dimensions
        files.write_json(cp.manifest, manifest)
        if cp.vectors.exists():
            shutil.rmtree(cp.vectors)
        vec = content_store.vectors(cp, embedder)
        hot.sort(key=lambda s: s.id)
        if hot:
            vs = embedder.embed([s.text[:content_store.HOT_TEXT_CHARS] for s in hot])
            vec.hot_upsert([{"source_id": s.id, "received_at": timeutil.iso(s.received_at), "vector": v}
                            for s, v in zip(hot, vs)])
        chunk_rows.sort(key=lambda x: x[0].chunk_id)
        by_year: dict[int, list[dict]] = {}
        for i in range(0, len(chunk_rows), 256):
            batch = chunk_rows[i:i + 256]
            for (c, sid, y), v in zip(batch, embedder.embed([c.text for c, _, _ in batch])):
                by_year.setdefault(y, []).append({"chunk_id": c.chunk_id, "source_id": sid, "node_ids": c.node_ids,
                                                  "year": y, "text_hash": src_mod.source_hash(c.text), "vector": v})
        for y, rs in by_year.items():
            vec.upsert_chunks(y, rs)
        manifest.derived_dirty = False
    manifest.tiers = {k: v for k, v in sorted(tiers.items()) if v}
    manifest.jobs = [*manifest.jobs, JobRecord(name="rebuild" + (" --verify" if verify_only else ""),
                                               started_at=started, ended_at=timeutil.now_utc(), outcome="ok")][-100:]
    files.write_json(cp.manifest, manifest)
