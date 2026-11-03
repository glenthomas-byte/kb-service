"""Background jobs (plan 10.1, D-034): each job is idempotent, runs when due, is recorded as a JobRecord and traced.
The sweep (every 15 minutes, Phase 3) asks run_due(); `kb jobs run <user> <job>` runs one now.

  identity_reminders  weekly   possible duplicates unanswered for 14 days → back on the owner's list (once a month)
  promote_details     weekly   a free-form detail on ≥ 5 entries of one type → suggested vocabulary addition
  close_month         daily    months older than the last two → yearly summaries + archive (acts only when due)
  backup              daily    knowledge bundle + content archive into <backups>/<user>/<date>/, last 14 kept
  restore_check       weekly   the newest backup restored into a scratch user and compared, then removed
  owner_checks        weekly   the owner's corrections re-checked (Phase 9, plan 9.5)

Last runs live in content/manifest.json → cursors["job:<name>"] (operational)."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable

from kb import timeutil, trace
from kb.schema.models import ContentManifest, IdentityLink, JobRecord
from kb.services.context import ctx
from kb.store import files, nodes

REMIND_AFTER_DAYS = 14
REMIND_EVERY_DAYS = 30
PROMOTE_MIN = 5


@dataclass
class Job:
    name: str
    every: timedelta
    run: Callable[[str, datetime], str]          # returns a one-line summary
    description: str


_JOBS: dict[str, Job] = {}


def register(job: Job) -> None:
    _JOBS[job.name] = job


def jobs() -> dict[str, Job]:
    return dict(_JOBS)


def _last(c, name: str) -> datetime | None:
    v = files.read_json(c.cp.manifest, ContentManifest).cursors.get(f"job:{name}")
    return datetime.fromisoformat(v.replace("Z", "+00:00")) if v else None


def _record(c, name: str, started: datetime, outcome: str, detail: str) -> None:
    with files.UserLock(c.cp.root):
        m = files.read_json(c.cp.manifest, ContentManifest)
        m.cursors = {**m.cursors, f"job:{name}": timeutil.iso(started)}
        m.jobs = [*m.jobs, JobRecord(name=f"job {name}", started_at=started, ended_at=timeutil.now_utc(),
                                     outcome=outcome, detail=detail[:500])][-100:]
        files.write_json(c.cp.manifest, m)


def run(user_id: str, name: str, now: datetime | None = None) -> str:
    if name not in _JOBS:
        raise KeyError(f"unknown job {name!r}; known: {', '.join(sorted(_JOBS))}")
    c = ctx(user_id)
    now = now or timeutil.now_utc()
    with trace.step("pipeline", f"job {name}") as st:
        try:
            summary = _JOBS[name].run(user_id, now)
            outcome = "ok"
        except Exception as e:                       # recorded; the job runs again when next due
            summary, outcome = f"failed: {type(e).__name__}: {e}"[:300], "failed"
        _record(c, name, now, outcome, summary)
        st["summary"] = summary
    return summary


def run_due(user_id: str, now: datetime | None = None) -> dict[str, str]:
    c = ctx(user_id)
    now = now or timeutil.now_utc()
    out = {}
    for name, job in sorted(_JOBS.items()):
        last = _last(c, name)
        if last is None or last + job.every <= now:
            out[name] = run(user_id, name, now)
    return out


def status(user_id: str) -> dict[str, dict]:
    c = ctx(user_id)
    m = files.read_json(c.cp.manifest, ContentManifest)
    out = {}
    for name, job in sorted(_JOBS.items()):
        last = _last(c, name)
        rec = next((j for j in reversed(m.jobs) if j.name == f"job {name}"), None)
        out[name] = {"every": str(job.every), "last_run": timeutil.iso(last) if last else None,
                     "next_due": timeutil.iso(last + job.every) if last else "now",
                     "outcome": rec.outcome if rec else None, "detail": rec.detail if rec else None,
                     "description": job.description}
    return out


# ---------------------------------------------------------------- identity_reminders (D-034 item 2)
def _identity_reminders(user_id: str, now: datetime) -> str:
    from kb.services.review import _open_proposals, save_proposals
    c = ctx(user_id)
    d = c.kp.record_dir("identity_links")
    old = set()
    for p in d.glob("*.json") if d.exists() else []:
        il = files.read_json(p, IdentityLink)
        if il.relation == "same_as" and il.status == "suspected" and \
                timeutil.to_utc(il.created_at) <= now - timedelta(days=REMIND_AFTER_DAYS):
            old.add(frozenset((il.a_id, il.b_id)))
    due = []
    for q in _open_proposals(c):
        t = q.target or {}
        if q.kind != "merge" or frozenset((t.get("keep_id"), t.get("drop_id"))) not in old:
            continue
        last = t.get("reminded_at")
        if last and datetime.fromisoformat(last.replace("Z", "+00:00")) > now - timedelta(days=REMIND_EVERY_DAYS):
            continue
        due.append(q.model_copy(update={"flags": sorted({*q.flags, "reminder"}),
                                        "target": {**t, "reminded_at": timeutil.iso(now)}}))
    if due:
        save_proposals(user_id, due, by="job")
    return f"{len(due)} possible duplicate(s) raised again"


# ---------------------------------------------------------------- promote_details (D-034 item 3)
def _promote_details(user_id: str, now: datetime) -> str:
    from kb.services.review import _all_proposals, schema_propose
    c = ctx(user_id)
    counts: Counter = Counter()
    for p in nodes.iter_node_paths(c.kp):                       # weekly job: a full pass is acceptable here
        e = nodes._read(p)
        if e.tombstone or e.type == "unclassified":
            continue
        for k in e.free_attributes:
            if not k.startswith("_"):
                counts[(e.type, k)] += 1
    asked = {(q.schema_change or {}).get("add_attribute", {}).get("type", "") + "." +
             (q.schema_change or {}).get("add_attribute", {}).get("name", "")
             for q in _all_proposals(c) if q.kind == "schema"}      # suggested before (any outcome): not again
    made = []
    for (t, k), n in sorted(counts.items()):
        if n >= PROMOTE_MIN and f"{t}.{k}" not in asked and k not in c.schema.entity_types.get(t, {}).get("attributes", {}):
            schema_propose(user_id, {"add_attribute": {"type": t, "name": k, "attr_type": "string"}},
                           reason=f"used on {n} {t} entries", by="job")
            made.append(f"{t}.{k} ({n})")
    return f"{len(made)} detail(s) suggested" + (f": {', '.join(made)}" if made else "")


def _close_month(user_id: str, now: datetime) -> str:
    from kb.jobs.close_month import close_months
    return close_months(user_id, now)


def _backup(user_id: str, now: datetime) -> str:
    from kb.jobs.backup import backup
    from kb.jobs.backup import BackupError
    b = backup(user_id, now)
    done = f"backup {b['path']} ({b['bytes'] // 1024} KB, {b['sources']} messages, {b['ids']} entries)"
    if b.get("copy", "ok") not in (None, "ok"):           # the local backup stands; the job fails so it is seen
        raise BackupError(f"{done}; copy elsewhere {b['copy']}")
    return done + (", copied elsewhere" if b.get("copy") == "ok" else "")


def _restore_check(user_id: str, now: datetime) -> str:
    from kb.jobs.backup import restore_check
    return restore_check(user_id, now)


def _owner_checks(user_id: str, now: datetime) -> str:
    from kb.quality.owner import owner_checks
    r = owner_checks(user_id)
    if not r["checks"]:
        return "no corrections with checks yet"
    bad = "; ".join(f["id"] for f in r["failing"][:5])
    return f"{r['holding']}/{r['checks']} checks from {r['corrections_with_checks']} correction(s) hold" + \
        (f" — no longer: {bad}" if bad else "")


def _compact(user_id: str, now: datetime) -> str:
    from kb.jobs.compact import compact
    r = compact(user_id)
    return (f"{r['content_tables'] + r['knowledge_tables']} vector table(s) compacted, history packed: "
            f"{r['before_bytes'] / 1e6:.1f} MB → {r['after_bytes'] / 1e6:.1f} MB")


def _purge_removed(user_id: str, now: datetime) -> str:
    from kb.jobs.purge import purge_removed
    n = purge_removed(user_id, now)
    return f"{n} removed message(s) cut to their id" if n else "nothing to purge"


register(Job("purge_removed", timedelta(days=1), _purge_removed,
             "messages removed more than 14 days ago are cut to their id (their text was kept for undo)"))
register(Job("compact", timedelta(days=1), _compact,
             "vector files compacted and the history packed, so the memory does not grow with every write"))
register(Job("owner_checks", timedelta(days=7), _owner_checks,
             "the owner's corrections, re-checked: what they changed must still hold (Phase 9)"))
register(Job("backup", timedelta(days=1), _backup,
             "a copy of the memory (knowledge with its history, messages) kept for 14 days"))
register(Job("restore_check", timedelta(days=7), _restore_check,
             "the newest backup restored into a scratch user and compared with the original"))
register(Job("close_month", timedelta(days=1), _close_month,
             "months older than the last two: yearly summaries on people, events compressed into the archive"))
register(Job("identity_reminders", timedelta(days=7), _identity_reminders,
             "possible duplicates unanswered for 14 days come back to the owner's list"))
register(Job("promote_details", timedelta(days=7), _promote_details,
             "details used on 5+ entries of one type are suggested for the vocabulary"))
