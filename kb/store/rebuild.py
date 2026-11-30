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
    sidecars_removed: int = 0                  # old <id>.md copies deleted (pages are built on request, D-051)
    entities: int = 0
    sources: int = 0
    text_documents: int = 0
    mention_entities: int = 0
    split_name_buckets: list[str] = Field(default_factory=list)
    sharded_types: list[str] = Field(default_factory=list)
    records_grouped: int = 0                  # proposals / answers moved into their groups (D-039 item 2)
    git_sha: str | None = None


def rebuild(user_id: str, *, embedder: Embedder, verify_only: bool = False) -> RebuildReport:
    report = RebuildReport()
    kp = KnowledgePaths(user_root(user_id) / "knowledge")
    cp = ContentPaths.for_user(user_id)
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

    # 7c. proposals and answers written before the groups go into them (D-039 item 2)
    if not verify_only:
        from kb.store.layout import ungrouped
        for p in ungrouped(kp):
            files.move_atomic(p, kp.record_path(p.parent.name, p.stem))
            report.records_grouped += 1

    # 3 + 7b. rewrite nodes whose truth changed (externalizes links over the limit); old .md copies go (D-051)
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
                files.write_atomic(p, data)
                written.append(p)
    if not verify_only:
        for p in sorted(kp.entities.glob("*/**/*.md")):
            p.unlink()
            report.sidecars_removed += 1
    report.entities = len(ents)

    if not verify_only:
        # 4. ids map and name index
        nodes.write_ids(kp, {i: e.type for i, e in ents.items()})
        manifest.split_name_buckets = names.build(kp, ents.values())
        from kb.store import open_proposals
        open_proposals.build(kp)
        from kb.store import entries as entries_mod
        entries_mod.build(kp, ents.values())
        from kb.connectors.structured import build_calendar_index
        build_calendar_index(kp, [ev for y in events_mod.years(kp) for ev in events_mod.read_year(kp, y)])
        report.split_name_buckets = manifest.split_name_buckets
        # 5. event summaries
        summaries = kp.indexes / "summaries"
        if summaries.exists():
            shutil.rmtree(summaries)
        for y in events_mod.years(kp, "encounter"):
            events_mod.write_summary(kp, y)
        # 6. entity vectors from each entry's page text (rebuild is how the embedding model is changed)
        manifest.embedding_model, manifest.embedding_dimensions = embedder.model_name, embedder.dimensions
        if kp.vectors.exists():
            shutil.rmtree(kp.vectors)
        vec = EntityVectors(kp.vectors, embedder.model_name, embedder.dimensions)
        live = sorted((e for e in ents.values() if not e.tombstone), key=lambda e: e.id)
        texts = [nodes.vector_text(e, names_of) for e in live]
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
    # 9. git: commit truth repairs, removed .md copies, sharding moves and the job record
    if not verify_only:
        git.tune(kp.root)
    report.git_sha = git.commit(kp.root, "job: rebuild" + (" --verify" if verify_only else ""))


# ---------------------------------------------------------------- content
REBUILD_BATCH = 256                     # sources per batch: memory stays flat however large the user


def _content(cp: ContentPaths, embedder: Embedder, verify_only: bool, report: RebuildReport) -> None:
    started = timeutil.now_utc()
    report.removed_temps += [str(p) for p in files.remove_orphan_temps(cp.root)]
    rows, tiers = [], Counter()
    mention_lines: dict[str, list[dict]] = {}
    domains: list[str] = []
    vec = None
    if not verify_only:
        text_mod.reset(cp.text_index)
        mentions_mod.reset(cp)
        if cp.vectors.exists():
            shutil.rmtree(cp.vectors)
        manifest = content_store.load_manifest(cp)
        manifest.embedding_model, manifest.embedding_dimensions = embedder.model_name, embedder.dimensions
        files.write_json(cp.manifest, manifest)
        vec = content_store.vectors(cp, embedder)
    words, batch = None if verify_only else content_store.text_index(cp), []

    def flush(batch: list) -> None:
        """One batch of sources: word index, recent table and passage vectors written, then let go (Phase 13
        finding: holding every passage and vector of a user at once took rebuild and restore to several GB)."""
        nonlocal words
        report.text_documents += words.put(batch)
        hot = [s for s in batch if s.tier in ("inbox", "staged")]
        if hot:
            vs = embedder.embed([s.text[:content_store.HOT_TEXT_CHARS] for s in hot])
            vec.hot_add([{"source_id": s.id, "received_at": timeutil.iso(s.received_at), "vector": v}
                         for s, v in zip(hot, vs)])
        chunk_rows = [r for s in batch for r in content_store.passage_rows(s)]
        by_year: dict[int, list[dict]] = {}
        for r, v in zip(chunk_rows, embedder.embed([r.text for r in chunk_rows]) if chunk_rows else []):
            by_year.setdefault(r.year, []).append({"chunk_id": r.chunk_id, "source_id": r.source_id,
                                                   "node_ids": r.node_ids, "year": r.year,
                                                   "text_hash": src_mod.source_hash(r.text), "vector": v})
        for y, rs in by_year.items():
            vec.add_chunks(y, rs)

    for p, s in src_mod.iter_all(cp):
        rows.append(src_mod.index_row(cp, s, p))
        tiers[s.tier] += 1
        if s.classification and s.classification.relevant and s.classification.domain not in domains:
            domains.append(s.classification.domain)
        for eid, line in mentions_mod.lines_for(s).items():
            mention_lines.setdefault(eid, []).append(line)
        if words is not None:
            batch.append(s)
            if len(batch) >= REBUILD_BATCH:
                flush(batch)
                batch = []
    if words is not None and batch:
        flush(batch)
    report.sources = len(rows)
    for p, s in src_mod.iter_removed(cp):          # removed by the owner: in the source index only (not imported again)
        rows.append(src_mod.index_row(cp, s, p))
    manifest = content_store.load_manifest(cp)
    if not verify_only:
        report.mention_entities = mentions_mod.build(cp, mention_lines)
        manifest.domains = [d for d in domains if d not in ("personal", "business")][:100]
        files.write_atomic(cp.source_index, "".join(
            json.dumps(r, sort_keys=True) + "\n" for r in sorted(rows, key=lambda r: r["id"])).encode())
        src_mod.forget_cache(cp)
        manifest.embedding_model, manifest.embedding_dimensions = embedder.model_name, embedder.dimensions
        manifest.derived_dirty = False
    manifest.tiers = {k: v for k, v in sorted(tiers.items()) if v}
    manifest.jobs = [*manifest.jobs, JobRecord(name="rebuild" + (" --verify" if verify_only else ""),
                                               started_at=started, ended_at=timeutil.now_utc(), outcome="ok")][-100:]
    files.write_json(cp.manifest, manifest)
