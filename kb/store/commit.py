"""The one write path for the knowledge area (plan 1.12, 2.7). Content has its own (kb.content.commit, D-025).

commit(cs) under the knowledge lock:
  1. validate everything against the merged schema (nothing is written if anything fails)
  2. truth: stage every file, then swap them into place together; then append events
  3. derived: name index, ids map, entity vectors (failures mark the manifest `derived_dirty`; rebuild repairs)
  4. feed  5. manifest  6. git (one commit per commit set)
"""
import hashlib
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from kb import timeutil
from kb.embed.base import Embedder
from kb.embed.base import check as check_embedder
from kb.logging import get_logger
from kb.schema import registry
from kb.schema.models import (Answer, Entity, Event, IdentityLink, Link, Model, Proposal, Series, Status, TestCase,
                              UserId, dump)
from kb.store import events as events_mod
from kb.store import feed as feed_mod
from kb.store import entries as entries_mod
from kb.store import files, git, names, nodes, open_proposals
from kb.store import manifest as manifest_mod
from kb.store.layout import KnowledgePaths, user_root
from kb.store.vectors import EntityVectors

log = get_logger(__name__)


class CommitSet(Model):
    user_id: UserId
    reason: str
    by: Literal["user", "auto", "job", "import"]
    entities_upsert: list[Entity] = []          # entity fields; links are managed only through links_upsert
    links_upsert: list[Link] = []               # new or modified (closed / retracted / disputed / re-pointed) links
    links_detach: list[tuple[str, str]] = []    # (entity id, link id): remove that entity's copy (merge / split re-points)
    events_append: list[Event] = []
    series_upsert: list[Series] = []            # recurring schedules (Phase 7)
    proposals_update: list[Proposal] = []
    identity_links_upsert: list[IdentityLink] = []
    answers_upsert: list[Answer] = []
    tests_upsert: list[TestCase] = []
    schema_update: dict | None = None           # replacement for knowledge/schema.json (validated by merge)
    feed: list[feed_mod.FeedEntry] = []         # empty → generated from the changes
    feed_extra: list[feed_mod.FeedEntry] = []   # appended to the generated entries (e.g. entity.split)
    reembed_entity_ids: list[str] = []
    retype: dict[str, str] = {}                 # entity id → new type, changed in place (Phase 10, plan 10.2)
    refresh_summaries: bool = False             # rebuild the template summary of every entity this touches (4.7)


class CommitResult(BaseModel):
    sha: str | None
    written_paths: list[str] = Field(default_factory=list)
    derived_updated: bool = True
    feed_seq_range: tuple[int, int] = (0, 0)
    warnings: list[str] = Field(default_factory=list)


class CommitValidationError(ValueError):
    pass


def _sidecar_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def commit(cs: CommitSet, *, embedder: Embedder, fail_at: str | None = None) -> CommitResult:
    kp = KnowledgePaths(user_root(cs.user_id) / "knowledge")
    if not kp.manifest.exists():
        raise CommitValidationError(f"user {cs.user_id} is not initialised")
    from kb import trace
    from kb import metrics
    with trace.step("store", f"save to knowledge: {cs.reason}", by=cs.by, entities=len(cs.entities_upsert),
                    links=len(cs.links_upsert), events=len(cs.events_append),
                    proposals=len(cs.proposals_update)) as st, files.UserLock(kp.root):
        t0 = time.perf_counter()
        r = _commit(kp, cs, embedder, fail_at)
        metrics.observe("kb_commit_seconds", time.perf_counter() - t0, area="knowledge")
        st["output"] = {"git_sha": r.sha, "files": len(r.written_paths), "feed": r.feed_seq_range,
                        "derived_updated": r.derived_updated, "warnings": r.warnings}
        st["summary"] = f"{len(r.written_paths)} files, git {(r.sha or '')[:8]}"
        return r


def _commit(kp: KnowledgePaths, cs: CommitSet, embedder: Embedder, fail_at: str | None) -> CommitResult:
    now = timeutil.now_utc()
    manifest = manifest_mod.load(kp)
    check_embedder(manifest, embedder)
    warnings: list[str] = []

    # ---------------------------------------------------------- 1. validate
    if cs.schema_update is not None:
        try:
            schema = registry.merge(registry.load_base(), registry.Schema.from_dict(cs.schema_update))
        except registry.SchemaError as e:
            raise CommitValidationError(f"schema update rejected: {e}") from e
    else:
        schema = registry.load_merged(kp.root)

    before: dict[str, Entity | None] = {}       # on-disk state, for the name index, counts and feed
    work: dict[str, Entity] = {}

    ids = nodes.read_ids(kp)                       # id → type, read once: lookups go straight to the file

    def get(eid: str) -> Entity:
        if eid in work:
            return work[eid]
        try:
            e = nodes.load_node(kp, eid, ids.get(eid), follow_merges=False, manifest=manifest)
        except nodes.NodeNotFound:
            raise CommitValidationError(f"link endpoint {eid} does not exist") from None
        before.setdefault(eid, e.model_copy())   # shallow: below, fields are replaced, never changed in place
        work[eid] = e
        return e

    retyped: dict[str, str] = {}                  # entity id → its type before this commit
    try:
        for eid, new_type in cs.retype.items():   # files move, link copies on both ends follow, ids stay
            if new_type not in schema.entity_types or new_type == "unclassified":
                raise CommitValidationError(f"entity {eid}: cannot re-type to {new_type!r}")
            e = get(eid)
            if e.type == new_type:
                continue
            retyped[eid] = e.type
            work[eid] = e = e.model_copy(update={"type": new_type})
            for l in list(e.links):
                nl = l.model_copy(update={"from_type": new_type if l.from_id == eid else l.from_type,
                                          "to_type": new_type if l.to_id == eid else l.to_type})
                if l.status != Status.retracted:
                    try:
                        registry.validate_link(nl, schema)
                    except registry.SchemaError as err:
                        raise CommitValidationError(f"entity {eid}: re-typing to {new_type} breaks a fact: {err}") \
                            from None
                for x in {eid, l.from_id, l.to_id}:
                    o = get(x)
                    o.links = [nl if y.id == l.id else y for y in o.links]
        for e in cs.entities_upsert:
            v, w = registry.validate_entity(e, schema)
            warnings += w
            if v.id not in before:
                try:          # the type is known, so this is one file check, not a search
                    before[v.id] = nodes.load_node(kp, v.id, v.type, follow_merges=False, manifest=manifest)
                except nodes.NodeNotFound:
                    before[v.id] = None
            old = before[v.id]
            if v.links:
                warnings.append(f"entity {v.id}: links in entities_upsert are ignored; use links_upsert")
            if old is not None and old.type != v.type and cs.retype.get(v.id) != v.type:
                raise CommitValidationError(f"entity {v.id}: type change {old.type} → {v.type} needs a migration")
            cur = work.get(v.id, old)                    # a re-typed entry already carries its updated link copies
            v = v.model_copy(update={"links": list(cur.links) if cur else [],
                                     "links_external": old.links_external if old else False})
            work[v.id] = v

        for eid, lid in cs.links_detach:
            e = get(eid)
            e.links = [l for l in e.links if l.id != lid]
        prior: dict[str, Link] = {}                 # link id → its version before this commit (any loaded copy)
        for old in before.values():
            for l in (old.links if old else []):
                prior.setdefault(l.id, l)

        new_link_ids: set[str] = set()
        link_changes: list[tuple[Link, Link | None]] = []
        for link in cs.links_upsert:
            link = registry.validate_link(link, schema)
            ends = [get(link.from_id), get(link.to_id)]
            for e, t in zip(ends, (link.from_type, link.to_type)):
                if e.type != t:
                    raise CommitValidationError(f"link {link.id}: endpoint {e.id} is a {e.type}, not a {t}")
                if e.tombstone and link.status != Status.retracted:   # a withdrawn fact may stay as history
                    raise CommitValidationError(f"link {link.id}: endpoint {e.id} is tombstoned")
            for e in ends:                           # endpoints load lazily: index their prior links now
                for l in (before.get(e.id).links if before.get(e.id) else []):
                    prior.setdefault(l.id, l)
            previous = prior.get(link.id)            # from either endpoint, or the entity it was detached from
            if previous is None:
                new_link_ids.add(link.id)
            link_changes.append((link, previous))
            for e in {x.id: x for x in ends}.values():
                e.links = [l for l in e.links if l.id != link.id] + [link]
    except (registry.SchemaError, ValueError) as e:
        if isinstance(e, CommitValidationError):
            raise
        raise CommitValidationError(str(e)) from e

    from kb.timeline import rules as rules_mod
    for s in cs.series_upsert:
        if s.kind not in schema.event_kinds:
            raise CommitValidationError(f"schedule {s.id}: unknown kind {s.kind!r}")
        try:
            rules_mod.parse(s.rule)
        except rules_mod.RuleError as e:
            raise CommitValidationError(f"schedule {s.id}: {e}") from None
    for ev in cs.events_append:
        if ev.kind not in schema.event_kinds:
            raise CommitValidationError(f"event {ev.id}: unknown kind {ev.kind!r}")
        if ev.kind == "run" and not ev.participants:
            raise CommitValidationError(f"run event {ev.id} needs its process as a participant")

    # ---------------------------------------------------------- 2. truth: stage, swap, append
    staged = files.StagedWrites()
    names_of = {eid: e.name for eid, e in work.items()}
    listed = None                                    # the entries index has every live entry's name (D-039 item 3)
    for eid, e in work.items():
        for l in nodes.sidecar_links(e):
            other = l.to_id if l.from_id == eid else l.from_id
            if other not in names_of:
                listed = entries_mod.read(kp) if listed is None else listed
                if other in listed:
                    names_of[other] = listed[other]["name"]
                    continue
                try:
                    names_of[other] = nodes.load_node(kp, other, follow_merges=False, manifest=manifest).name
                except nodes.NodeNotFound:
                    pass
    if cs.refresh_summaries:
        from kb.store import summary
        for e in work.values():
            if not e.tombstone:
                e.summary = summary.render(e, names_of)
    for e in work.values():
        for p, data in nodes.node_files(kp, e, manifest, names_of).items():
            staged.add(p, data)
    for kind, objs in (("proposals", cs.proposals_update), ("identity_links", cs.identity_links_upsert),
                       ("series", cs.series_upsert),
                       ("answers", cs.answers_upsert), ("tests", cs.tests_upsert)):
        for o in objs:
            staged.add_json(kp.record_path(kind, o.id), o)
    if cs.schema_update is not None:
        staged.add_json(kp.schema, cs.schema_update)
    written = staged.run(fail_at)
    for kind, objs in (("proposals", cs.proposals_update), ("answers", cs.answers_upsert)):
        for o in objs:                                # written before the groups (D-039 item 2): moved now
            flat = kp.record_dir(kind) / f"{o.id}.json"
            if flat != kp.record_path(kind, o.id) and flat.exists():
                flat.unlink()
                written.append(flat)
    for eid, old_type in retyped.items():            # the files under the old type folder go
        op = nodes.locate(kp, eid, old_type, manifest)
        for f in (op, op.with_suffix(".md"), op.with_name(f"{eid}.links.jsonl")):
            if f.exists():
                f.unlink()
                written.append(f)
    if cs.events_append:
        written += events_mod.append_events(kp, cs.events_append)

    # ---------------------------------------------------------- 3. derived
    derived_ok = True
    t_derived = time.perf_counter()
    try:
        split = manifest.split_name_buckets
        pending: dict[Path, dict] = {}
        for eid, e in work.items():
            old = before.get(eid)
            if old is None or names.keys_for(old) != names.keys_for(e) or old.tombstone != e.tombstone \
                    or old.type != e.type \
                    or (old.summary or old.name)[:80] != (e.summary or e.name)[:80]:
                names.update_files(kp, old, e, split, pending)
            ids[eid] = e.type
        names.write_pending(pending)
        nodes.write_ids(kp, ids)
        open_proposals.update(kp, cs.proposals_update)
        entries_mod.update(kp, list(work.values()))

        vec = EntityVectors(kp.vectors, embedder.model_name, embedder.dimensions)
        todo: list[tuple[Entity, str]] = []
        for eid, old_type in retyped.items():
            vec.delete(old_type, [eid])
        for eid, e in work.items():
            if e.tombstone:
                vec.delete(e.type, [eid])
                continue
            text = nodes.vector_text(e, names_of)
            old = before.get(eid)
            changed = old is None or eid in retyped or nodes.vector_text(old, names_of) != text
            if changed or eid in cs.reembed_entity_ids:
                todo.append((e, text))
        if todo:
            vectors = embedder.embed([t for _, t in todo])
            by_type: dict[str, list] = {}
            for (e, text), v in zip(todo, vectors):
                by_type.setdefault(e.type, []).append((e.id, v, _sidecar_hash(text)))
            for t, rows in by_type.items():
                vec.upsert(t, rows)
    except Exception as e:  # derived files never block truth; rebuild repairs them
        derived_ok = False
        manifest.derived_dirty = True
        log.warning("derived update failed", user=cs.user_id, error=f"{type(e).__name__}: {e}")
    from kb import metrics
    metrics.observe("kb_index_write_seconds", time.perf_counter() - t_derived, area="knowledge")

    # ---------------------------------------------------------- 4. feed
    entries = cs.feed or (_feed_for(cs, before, work, link_changes, now) + list(cs.feed_extra)
                          + [feed_mod.entry(feed_mod.FeedOp.entity_retyped, cs.by, now,
                                            cs.reason if cs.proposals_update else None,
                                            entity=eid, **{"from": t, "to": work[eid].type})
                             for eid, t in retyped.items()])
    legacy_feed = kp.feed.with_suffix(".jsonl")
    if legacy_feed.exists():                         # moved into the pieces folder by this append
        written.append(legacy_feed)
    seq = feed_mod.append_feed(kp.feed, entries)
    if entries:
        written.append(kp.feed)

    # ---------------------------------------------------------- 5. manifest (derived counts, incremental)
    counts = Counter(manifest.counts)
    for eid, e in work.items():
        old = before.get(eid)
        was = old is not None and not old.tombstone
        now_live = not e.tombstone
        if was and now_live and old.type != e.type:
            counts[old.type] -= 1
            counts[e.type] += 1
        elif was and not now_live:
            counts[e.type] -= 1
        elif now_live and not was:
            counts[e.type] += 1
    counts["links"] += len(new_link_ids)
    upserted = {l.id for l in cs.links_upsert}
    counts["links"] -= len({lid for _, lid in cs.links_detach if lid not in upserted})
    counts["events"] += sum(1 for ev in cs.events_append if ev.kind == "encounter")
    counts["runs"] += sum(1 for ev in cs.events_append if ev.kind == "run")
    manifest.counts = {k: v for k, v in sorted(counts.items()) if v}
    manifest.schema_version = schema.schema_version      # also follows a newer base schema (e.g. 1.2.0 → 1.3.0)
    manifest_mod.save(kp, manifest)
    written.append(kp.manifest)

    # ---------------------------------------------------------- 6. git
    sha = git.commit(kp.root, f"{cs.by}: {cs.reason}", written)
    return CommitResult(sha=sha, written_paths=[str(p) for p in written], derived_updated=derived_ok,
                        feed_seq_range=seq, warnings=warnings)


def _feed_for(cs: CommitSet, before: dict, work: dict, link_changes, now) -> list[feed_mod.FeedEntry]:
    F, out, by = feed_mod.FeedOp, [], cs.by
    pid = cs.reason if cs.proposals_update else None
    for eid, e in work.items():
        if eid not in {x.id for x in cs.entities_upsert}:
            continue
        old = before.get(eid)
        if old is None:
            out.append(feed_mod.entry(F.entity_created, by, now, pid, entity=eid))
        elif e.tombstone and not old.tombstone:
            op = F.entity_merged if e.merged_into else F.entity_tombstoned
            out.append(feed_mod.entry(op, by, now, pid, entity=eid, into=e.merged_into or ""))
        elif old.tombstone and not e.tombstone:
            out.append(feed_mod.entry(F.entity_restored, by, now, pid, entity=eid))
        else:
            out.append(feed_mod.entry(F.entity_updated, by, now, pid, entity=eid))
    for link, prev in link_changes:
        if prev is None:
            op = F.link_created
        elif link.status == Status.retracted and prev.status != Status.retracted:
            op = F.link_retracted
        elif link.status == Status.disputed and prev.status != Status.disputed:
            op = F.link_disputed
        elif link.valid_to and not prev.valid_to:
            op = F.link_closed
        elif link.status == Status.confirmed and prev.status == Status.proposed:
            op = F.link_confirmed
        else:  # other edits (attributes, provenance): recorded against the entities
            op = F.entity_updated
        out.append(feed_mod.entry(op, by, now, pid, link=link.id, **{"from": link.from_id, "to": link.to_id}))
    for ev in cs.events_append:
        out.append(feed_mod.entry(F.event_appended, by, now, pid, event=ev.id))
    for s in cs.series_upsert:
        out.append(feed_mod.entry(F.series_changed, by, now, pid, series=s.id))
    for p in cs.proposals_update:
        if p.status == "confirmed":
            out.append(feed_mod.entry(F.proposal_confirmed, by, now, p.id, proposal=p.id))
        elif p.status == "rejected":
            out.append(feed_mod.entry(F.proposal_rejected, by, now, p.id, proposal=p.id))
        elif p.status == "auto_applied":
            out.append(feed_mod.entry(F.proposal_auto_applied, by, now, p.id, proposal=p.id))
        elif p.status == "undone":
            out.append(feed_mod.entry(F.proposal_undone, by, now, p.id, proposal=p.id))
    if cs.schema_update is not None:
        out.append(feed_mod.entry(F.schema_changed, by, now, pid))
    return out
