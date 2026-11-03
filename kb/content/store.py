"""Content area: init, manifest, and its one write path (D-019, D-025).

commit_content(cs) under the content lock:
  1. validate  2. write source files to their tier (archive: compressed, never overwritten; the old tier file is
  removed after the new one is in place)  3. source index (append)  4. derived: hot and passage vectors (passages of every tier), word index, mentions index
  5. feed  6. manifest tiers.  No git: content is append-only (D-019)."""
import time
from collections import Counter
from typing import Literal

from pydantic import BaseModel, Field

from kb import timeutil
from kb.content import chunks as chunks_mod
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content.layout import ContentPaths, year_of
from kb.content.text_index import TextIndex
from kb.content.vectors import ContentVectors
from kb.embed.base import Embedder
from kb.embed.base import check as check_embedder
from kb.logging import get_logger
from kb.schema.models import ChunkRow, ContentManifest, JobRecord, Model, Source, UserId
from kb.store import feed as feed_mod
from kb.store import files

log = get_logger(__name__)
HOT_TEXT_CHARS = 2000


class ArchiveConflict(RuntimeError):
    pass


class ContentCommitSet(Model):
    user_id: UserId
    reason: str
    by: Literal["user", "auto", "job", "import"]
    sources_put: list[Source] = []              # create or update (tier moves, classification, chunks, flags)
    chunks_upsert: list[ChunkRow] = []          # extra passage rows (normally derived from archived sources)
    chunks_delete_by_source: list[str] = []
    hot_delete: list[str] = []
    feed: list[feed_mod.FeedEntry] = []


class ContentCommitResult(BaseModel):
    written_paths: list[str] = Field(default_factory=list)
    derived_updated: bool = True
    feed_seq_range: tuple[int, int] = (0, 0)


def init_content(user_id: str, embedder_model: str, dims: int) -> ContentManifest:
    cp = ContentPaths.for_user(user_id)
    for d in (cp.inbox, cp.staged, cp.archive, cp.indexes, cp.mentions):
        d.mkdir(parents=True, exist_ok=True)
    m = ContentManifest(user_id=user_id, created_at=timeutil.now_utc(), embedding_model=embedder_model,
                        embedding_dimensions=dims)
    files.write_json(cp.manifest, m)
    cp.feed.touch()
    return m


def load_manifest(cp: ContentPaths) -> ContentManifest:
    return files.read_json(cp.manifest, ContentManifest)


def vectors(cp: ContentPaths, embedder: Embedder) -> ContentVectors:
    check_embedder(load_manifest(cp), embedder)
    return ContentVectors(cp.chunk_vectors, cp.hot_vectors, embedder.model_name, embedder.dimensions)


def text_index(cp: ContentPaths) -> TextIndex:
    return TextIndex(cp.text_index)


def passage_rows(s: Source) -> list[ChunkRow]:
    """The rows for the passage-vector tables; none for noise."""
    if s.noise:
        return []
    y = year_of(s)
    return [ChunkRow(chunk_id=c.chunk_id, source_id=s.id, year=y, text=c.text, node_ids=c.node_ids)
            for c in chunks_mod.passages(s)]


def commit_content(cs: ContentCommitSet, *, embedder: Embedder) -> ContentCommitResult:
    cp = ContentPaths.for_user(cs.user_id)
    if not cp.manifest.exists():
        raise ValueError(f"user {cs.user_id} is not initialised")
    from kb import trace
    from kb import metrics
    with trace.step("content", f"save to content: {cs.reason}", sources=len(cs.sources_put)) as st, \
            files.UserLock(cp.root):
        t0 = time.perf_counter()
        r = _commit(cp, cs, embedder)
        metrics.observe("kb_commit_seconds", time.perf_counter() - t0, area="content")
        st["output"] = {"files": [p.split("/content/")[-1] for p in r.written_paths], "feed": r.feed_seq_range}
        st["summary"] = f"{len(r.written_paths)} files"
        return r


def _commit(cp: ContentPaths, cs: ContentCommitSet, embedder: Embedder) -> ContentCommitResult:
    now = timeutil.now_utc()
    manifest = load_manifest(cp)
    check_embedder(manifest, embedder)
    F = feed_mod.FeedOp
    written, index_rows, feed_entries = [], [], list(cs.feed)
    hot_add: list[Source] = []
    hot_remove = set(cs.hot_delete)
    chunk_rows: list[ChunkRow] = list(cs.chunks_upsert)
    chunk_delete: set[str] = set(cs.chunks_delete_by_source)
    node_updates: dict[int, dict[str, list[str]]] = {}      # year → chunk id → node ids (text unchanged)
    node_rows: dict[str, ChunkRow] = {}
    text_put: list[Source] = []
    mention_put: list[tuple[Source, Source | None]] = []
    removed: list[Source] = []                  # removed by the owner now: out of every index (Phase 13)
    tiers = Counter(manifest.tiers)

    for s in cs.sources_put:
        s = s.model_copy(update={"hash": s.hash or src_mod.source_hash(s.text, s.content_pointers)})
        old_path = src_mod.locate(cp, s.id)
        old = src_mod.read_file(old_path) if old_path else None
        if s.tier == "archive" and not s.chunks and not s.noise:
            s = s.model_copy(update={"chunks": chunks_mod.chunks_for(s)})
        new_path = cp.tier_path(s)
        s = s.model_copy(update={"manifest_path": cp.rel(new_path)})
        removing = s.removed_at is not None and (old is None or old.removed_at is None)
        restoring = old is not None and old.removed_at is not None and s.removed_at is None
        if s.removed_at is not None:
            files.write_zstd_json(new_path, s)
        elif s.tier == "archive":
            if new_path.exists():
                raise ArchiveConflict(f"source {s.id} is already archived at {cp.rel(new_path)}")
            files.write_zstd_json(new_path, s)
        else:
            files.write_json(new_path, s)
        if old_path and old_path != new_path:
            old_path.unlink()
        written.append(new_path)
        index_rows.append(src_mod.index_row(cp, s, new_path))
        if old is not None and old.removed_at is None:
            tiers[old.tier] -= 1
        if s.removed_at is None:
            tiers[s.tier] += 1
        if not cs.feed and (removing or restoring):
            feed_entries.append(feed_mod.entry(F.source_removed if removing else F.source_restored, cs.by, now,
                                               source=s.id))
        elif not cs.feed:
            if old is None:
                feed_entries.append(feed_mod.entry(F.source_created, cs.by, now, source=s.id))
            elif s.tier == "archive" and old.tier != "archive":
                feed_entries.append(feed_mod.entry(F.source_archived, cs.by, now, source=s.id))
            elif s.tier != old.tier:
                feed_entries.append(feed_mod.entry(F.source_moved, cs.by, now, source=s.id))
            elif s.disputed and not old.disputed:
                feed_entries.append(feed_mod.entry(F.source_disputed, cs.by, now, source=s.id))
        if s.removed_at is not None:
            if removing and old is not None:
                removed.append(old)
                chunk_delete.add(s.id)
                hot_remove.add(s.id)
            continue
        if restoring:
            old = None                                  # every index takes it again, as if it had just arrived
        if s.tier in ("inbox", "staged") and (old is None or old.tier == "archive"):
            hot_add.append(s)
        if s.tier == "archive":
            hot_remove.add(s.id)
        # passages are embedded once per text; a tier move with the same passages only updates the word index, and
        # passages that only mention more entries now keep their vectors (Phase 13 finding)
        rows, before = passage_rows(s), passage_rows(old) if old is not None else []
        same_text = [(r.chunk_id, r.text, r.year) for r in rows] == [(r.chunk_id, r.text, r.year) for r in before]
        if same_text and [r.node_ids for r in rows] != [r.node_ids for r in before]:
            node_updates.setdefault(rows[0].year, {}).update({r.chunk_id: r.node_ids for r in rows})
            node_rows.update({r.chunk_id: r for r in rows})
        elif [r.model_dump() for r in rows] != [r.model_dump() for r in before]:
            if before:
                chunk_delete.add(s.id)
            chunk_rows += rows
        text_put.append(s)
        mention_put.append((s, old))

    src_mod.index_append(cp, index_rows)

    def _vectors():
        vec = vectors(cp, embedder)
        for sid in sorted(chunk_delete):
            vec.delete_chunks_by_source(sid)
        vec.hot_delete(sorted(hot_remove))
        for y, nodes in node_updates.items():
            missing = vec.set_chunk_nodes(y, nodes)       # a passage not stored yet is embedded below
            chunk_rows.extend(node_rows[c] for c in missing)
        if hot_add:
            vs = embedder.embed([s.text[:HOT_TEXT_CHARS] for s in hot_add])
            vec.hot_upsert([{"source_id": s.id, "received_at": timeutil.iso(s.received_at), "vector": v}
                            for s, v in zip(hot_add, vs)])
        if chunk_rows:
            vs = embedder.embed([r.text for r in chunk_rows])
            by_year: dict[int, list[dict]] = {}
            for r, v in zip(chunk_rows, vs):
                by_year.setdefault(r.year, []).append(
                    {"chunk_id": r.chunk_id, "source_id": r.source_id, "node_ids": r.node_ids, "year": r.year,
                     "text_hash": src_mod.source_hash(r.text), "vector": v})
            for y, rows in by_year.items():
                vec.upsert_chunks(y, rows)

    def _words():
        put_ids = {s.id for s in text_put}
        text_index(cp).put(text_put, remove=[i for i in [*cs.chunks_delete_by_source, *(s.id for s in removed)]
                                             if i not in put_ids])

    def _mentions():
        for s, old in mention_put:
            mentions_mod.append(cp, s, old)
        for s in removed:
            mentions_mod.drop_source(cp, s)

    # each derived index is independent: one failing marks the area dirty (rebuild fixes it) without stopping the rest
    derived_ok = True
    for name, step in (("vectors", _vectors), ("word index", _words), ("mentions index", _mentions)):
        try:
            step()
        except Exception as e:
            derived_ok = False
            manifest.derived_dirty = True
            log.warning("content derived update failed", user=cs.user_id, index=name,
                        error=f"{type(e).__name__}: {e}")

    seq = feed_mod.append_feed(cp.feed, feed_entries)
    manifest.tiers = {k: v for k, v in sorted(tiers.items()) if v}
    files.write_json(cp.manifest, manifest)
    return ContentCommitResult(written_paths=[str(p) for p in written], derived_updated=derived_ok,
                               feed_seq_range=seq)


def add_job(cp: ContentPaths, job: JobRecord) -> None:
    m = load_manifest(cp)
    m.jobs = [*m.jobs, job][-100:]
    files.write_json(cp.manifest, m)
