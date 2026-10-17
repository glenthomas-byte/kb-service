"""Sweep (plan 3.6): keeps every user's messages moving. Run by the scheduler every `sweep.every_minutes`, or by
`kb sweep <user>`. Each part is idempotent and independent: a failure is recorded and the rest still runs.

  1. expire AI-task leases
  2. follow knowledge-feed merges / deletions in the mentions index
  3. triage tasks for inbox messages that have none (stored before triage existed, or their task failed);
     extract tasks for kept (staged) messages that have none and no open extraction (Phase 4.8)
  4. untriaged_policy (move on unsorted after inbox_max_age_minutes, when set to `stage`)
  5. prune the recent-messages vectors (hot table) and old traces
  6. run connectors that are due (content/connectors.json)
  7. record last_sweep and a job record with counts"""
from datetime import datetime, timedelta, timezone

from pydantic import BaseModel, Field

from kb import config, timeutil, trace
from kb.content import mentions as mentions_mod
from kb.content import sources as src_mod
from kb.content import store as content_store
from kb.ingest import triage
from kb.schema.models import ContentManifest, JobRecord
from kb.services.context import ctx, embedder
from kb.store import feed as feed_mod
from kb.store import files
from kb.tasks import queue


class SweepReport(BaseModel):
    user_id: str
    leases_expired: int = 0
    mentions_merged: int = 0
    mentions_tombstoned: int = 0
    triage_tasks_created: int = 0
    messages_given_triage: int = 0
    extract_tasks_created: int = 0
    moved_on_unsorted: int = 0
    traces_pruned: int = 0
    connector_runs: int = 0
    connector_stored: int = 0
    jobs_run: dict[str, str] = Field(default_factory=dict)
    inbox: int = 0
    staged: int = 0
    triage_waiting: int = 0
    errors: list[str] = Field(default_factory=list)


def _part(report: SweepReport, name: str, fn) -> None:
    with trace.step("pipeline", f"sweep: {name}") as st:
        try:
            st["summary"] = fn() or "done"
        except Exception as e:                        # recorded; the other parts still run
            report.errors.append(f"{name}: {type(e).__name__}: {e}"[:300])
            st["summary"] = f"failed: {type(e).__name__}"


def sweep(user_id: str, now=None, channel: str = "scheduler") -> SweepReport:
    now = now or timeutil.now_utc()
    c = ctx(user_id)
    r = SweepReport(user_id=user_id)
    started = timeutil.now_utc()
    with trace.start("sweep", {"user": user_id}, channel=channel, user_id=user_id):

        def leases():
            r.leases_expired = queue.expire(user_id)
            return f"{r.leases_expired} expired"

        def mentions():
            cursor = int(content_store.load_manifest(c.cp).cursors.get(mentions_mod.CURSOR, 0))
            entries = list(feed_mod.read_feed(c.kp.feed, since_seq=cursor))
            with files.UserLock(c.cp.root):
                done = mentions_mod.apply_knowledge_feed(c.cp, entries)
            r.mentions_merged, r.mentions_tombstoned = done["merged"], done["tombstoned"]
            return f"{len(entries)} feed entries read; {done['merged']} merges, {done['tombstoned']} deletions"

        def missing_triage():
            grace = timedelta(minutes=int(config.get("sweep", "triage_grace_minutes", default=2)))
            covered = queue.open_parent_ids(user_id, triage.KIND, "source_ids")
            todo = []
            for p in sorted(c.cp.inbox.glob("*.json")):              # the inbox is the small, short-lived tier
                s = src_mod.read_file(p)
                if s.id not in covered and (s.ingested_at is None or s.ingested_at < now - grace):
                    todo.append(s)
            made = triage.create_tasks(user_id, todo, interactive=False) if todo else []
            r.triage_tasks_created, r.messages_given_triage = len(made), len(todo)
            return f"{len(todo)} messages without a task → {len(made)} task(s)"

        def missing_extract():
            from kb.extract import extract
            from kb.services.review import _all_proposals
            grace = timedelta(minutes=int(config.get("sweep", "triage_grace_minutes", default=2)))
            from kb.extract import review_split
            from kb.services.review import save_proposals
            covered = queue.open_parent_ids(user_id, extract.KIND, "source_ids") | \
                queue.open_parent_ids(user_id, "dedupe", "source_ids")
            stuck = []
            for p in _all_proposals(c):
                if p.status != "open" or p.kind != "extraction" or p.parent_id is not None:
                    continue
                if review_split.enabled() and "awaiting_dedupe" not in p.flags:
                    stuck.append(p)                       # should have been stored: storing failed (left behind)
                else:
                    covered |= set(p.source_ids)          # waiting for a duplicate check, or for the owner
            if stuck:
                save_proposals(user_id, [p.model_copy(update={"status": "superseded", "decided_at": now,
                                                              "decided_by": "auto",
                                                              "outcome": {"stuck": "storing failed; extracted again"}})
                                         for p in stuck])
            todo = []
            for p in sorted(c.cp.staged.glob("*.json")):              # staged is short-lived too
                moved = datetime.fromtimestamp(p.stat().st_mtime, timezone.utc)
                s = src_mod.read_file(p)
                if s.id not in covered and moved < now - grace:
                    todo.append(s)
            r.extract_tasks_created = len(extract.create_tasks(user_id, todo)) if todo else 0
            return f"{len(todo)} kept message(s) without an extraction → task(s)"

        def untriaged():
            moved = triage.stage_overdue(user_id, now)
            r.moved_on_unsorted = len(moved)
            return f"{len(moved)} moved on unsorted (policy {config.get('tiers', 'untriaged_policy', default='wait')})"

        def prune():
            days = int(config.get("tiers", "hot_vector_retention_days", default=3))
            with files.UserLock(c.cp.root):
                content_store.vectors(c.cp, embedder()).hot_prune(timeutil.iso(now - timedelta(days=days)))
            r.traces_pruned = trace.prune(user_id)
            from kb.retrieve import retrieve as retrieve_mod
            retrieve_mod.prune(user_id, now)                        # answer material older than 7 days
            return f"recent-message vectors older than {days} days dropped; {r.traces_pruned} old traces removed"

        def connectors():
            from kb.connectors import base
            runs = base.run_due(user_id, now)
            r.connector_runs, r.connector_stored = len(runs), sum(x.stored for x in runs)
            failed = [f"{x.connector}:{x.scope}: {x.error}" for x in runs if x.error]
            if failed:
                raise RuntimeError("; ".join(failed))
            return f"{len(runs)} run(s), {r.connector_stored} stored"

        def background_jobs():
            from kb.jobs import registry
            r.jobs_run = registry.run_due(user_id, now)
            return f"{len(r.jobs_run)} job(s) due: " + ", ".join(r.jobs_run) if r.jobs_run else "none due"

        for name, fn in (("expire task leases", leases), ("follow merges in the mentions index", mentions),
                         ("triage tasks for messages without one", missing_triage),
                         ("extract tasks for kept messages without one", missing_extract),
                         ("untriaged policy", untriaged), ("prune", prune), ("connectors", connectors),
                         ("background jobs", background_jobs)):
            _part(r, name, fn)

        with trace.step("content", "sweep: record") as st:
            r.triage_waiting = queue.summary(user_id).get(triage.KIND, {}).get("waiting", 0)
            with files.UserLock(c.cp.root):
                m = files.read_json(c.cp.manifest, ContentManifest)
                r.inbox, r.staged = m.tiers.get("inbox", 0), m.tiers.get("staged", 0)
                m.last_sweep = now
                m.jobs = [*m.jobs, JobRecord(
                    name="sweep", started_at=started, ended_at=timeutil.now_utc(),
                    outcome="partial" if r.errors else "ok",
                    detail=(f"inbox {r.inbox}, staged {r.staged}, triage waiting {r.triage_waiting}, "
                            f"new triage tasks {r.triage_tasks_created}, new extract tasks {r.extract_tasks_created}, "
                            f"moved on {r.moved_on_unsorted}"
                            + (f"; errors: {'; '.join(r.errors)}" if r.errors else ""))[:500])][-100:]
                files.write_json(c.cp.manifest, m)
            st["output"] = r.model_dump()
            st["summary"] = "ok" if not r.errors else f"{len(r.errors)} part(s) failed"
    return r
