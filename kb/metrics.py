"""Watching it (plan 13.4, D-038 item 7): `GET /metrics` in Prometheus text format and the operator's view
(`/api/admin/*`, D-038 item 6). Built from what the server already sees and the stores, no extra agent:

  counted as they happen   requests by tool, channel and status with a latency histogram (the trace middleware);
                           knowledge / content commit and index-write durations (the stores)
  read when asked          per user: AI tasks waiting by kind and the oldest's age, inbox / staged backlog and the
                           oldest's age, each job's last outcome and failures in a row, the restore check, disk use,
                           last activity, counts — cached for a minute (disk for ten), never memory content

Counters live in this process: they start from zero when the server starts, as Prometheus expects."""
import os
import threading
import time
from collections import Counter, deque
from pathlib import Path

from kb import config, timeutil

BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0)
SNAPSHOT_SECONDS = 60
DISK_SECONDS = 600

_lock = threading.Lock()
_requests: Counter = Counter()                       # (tool, channel, status) → count
_hist: dict[tuple, list] = {}                        # (metric, labels) → [bucket counts…, sum, count]
_errors: dict[str, deque] = {}                       # user → times of failed requests (the last day)
_cache: dict[str, tuple[float, object]] = {}


def _observe(metric: str, labels: tuple, seconds: float) -> None:
    h = _hist.setdefault((metric, labels), [0] * len(BUCKETS) + [0.0, 0])
    for i, b in enumerate(BUCKETS):
        if seconds <= b:
            h[i] += 1
    h[-2] += seconds
    h[-1] += 1


def observe_request(tool: str, channel: str, status: int, seconds: float, user: str | None) -> None:
    with _lock:
        _requests[(tool, channel, str(status))] += 1
        _observe("kb_request_seconds", (("tool", tool),), seconds)
        if status >= 500 or (status >= 400 and status not in (401, 403, 404, 409, 422, 429)):
            q = _errors.setdefault(user or "-", deque())
            q.append(time.time())


def observe(metric: str, seconds: float, **labels: str) -> None:
    """A duration: kb_commit_seconds{area}, kb_index_write_seconds{area}."""
    with _lock:
        _observe(metric, tuple(sorted(labels.items())), seconds)


def errors_last_day(user: str) -> int:
    with _lock:
        q = _errors.get(user)
        if not q:
            return 0
        cut = time.time() - 86400
        while q and q[0] < cut:
            q.popleft()
        return len(q)


def reset() -> None:
    with _lock:
        _requests.clear()
        _hist.clear()
        _errors.clear()
        _cache.clear()


# ---------------------------------------------------------------- per user, from the stores
def _cached(key: str, seconds: float, fn):
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < seconds:
        return hit[1]
    v = fn()
    _cache[key] = (time.time(), v)
    return v


def _du(p: Path) -> int:
    total = 0
    for dirpath, _, names in os.walk(p):
        for n in names:
            try:
                total += os.lstat(os.path.join(dirpath, n)).st_size
            except OSError:
                pass
    return total


def _oldest_age(folder: Path, now: float) -> float | None:
    ages = [now - p.stat().st_mtime for p in folder.glob("*.json")] if folder.exists() else []
    return max(ages) if ages else None


def user_snapshot(user_id: str) -> dict:
    """What an operator may see about one user: counts and ages, never content."""
    def build():
        from kb.content.store import load_manifest
        from kb.jobs import backup
        from kb.services.context import ctx
        from kb.store import feed as feed_mod
        from kb.store import files
        from kb.store import manifest as manifest_mod
        from kb.tasks.queue import TaskPaths, _open_tasks
        c = ctx(user_id)
        now = time.time()
        m, cm = manifest_mod.load(c.kp), load_manifest(c.cp)
        tasks: dict[str, dict] = {}
        for t in _open_tasks(TaskPaths.for_user(user_id)):
            k = tasks.setdefault(t.kind, {"waiting": 0, "oldest_seconds": 0.0})
            if t.status == "waiting":
                k["waiting"] += 1
                k["oldest_seconds"] = max(k["oldest_seconds"], now - timeutil.to_utc(t.created_at).timestamp())
        jobs: dict[str, dict] = {}
        for j in cm.jobs:                                   # oldest first
            if j.name.startswith("job "):
                rec = jobs.setdefault(j.name[4:], {"runs": 0, "failures": 0, "failed_in_a_row": 0, "last": None})
                rec["runs"] += 1
                bad = j.outcome not in ("ok", "partial")
                rec["failures"] += bad
                rec["failed_in_a_row"] = rec["failed_in_a_row"] + 1 if bad else 0
                rec["last"] = j.outcome
        last = feed_mod.last_seq(c.kp.feed)
        last_ts = None
        for p in reversed(feed_mod._pieces(c.kp.feed)):
            row = files.last_jsonl(p)
            if row:
                last_ts = row.get("ts")
                break
        bks = backup.list_backups(user_id)
        return {"user": user_id, "counts": dict(m.counts or {}), "messages": dict(cm.tiers),
                "ai_tasks": tasks,
                "inbox_oldest_seconds": _oldest_age(c.cp.inbox, now),
                "staged_oldest_seconds": _oldest_age(c.cp.staged, now),
                "jobs": jobs, "restore_check_ok": (jobs.get("restore_check") or {}).get("last") in (None, "ok"),
                "backups": len(bks), "last_backup": bks[-1].name if bks else None,
                "feed_seq": last, "last_activity": last_ts}
    snap = dict(_cached(f"snap:{user_id}", SNAPSHOT_SECONDS, build))
    from kb.store.layout import content_dir, user_root
    root = user_root(user_id)
    areas = {"knowledge": root / "knowledge", "content": content_dir(user_id), "tasks": root / "tasks"}
    snap["disk_bytes"] = _cached(f"disk:{user_id}", DISK_SECONDS, lambda: {
        a: _du(p) for a, p in areas.items() if p.exists()})
    snap["errors_last_day"] = errors_last_day(user_id)
    from kb.tasks import server
    snap["server_ai_spent_today_usd"] = round(server.spent(user_id), 4)
    return snap


def disk_used_fraction() -> float:
    import shutil
    u = shutil.disk_usage(config.users_root())
    return u.used / u.total if u.total else 0.0


# ---------------------------------------------------------------- Prometheus text
def _labels(pairs) -> str:
    pairs = list(pairs)
    if not pairs:
        return ""
    esc = lambda v: str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
    return "{" + ",".join(f'{k}="{esc(v)}"' for k, v in pairs) + "}"


def render(users: list[str]) -> str:
    out: list[str] = []

    def head(name, kind, help_):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {kind}")
    with _lock:
        head("kb_requests_total", "counter", "API requests by tool, channel and status")
        for (tool, ch, st), n in sorted(_requests.items()):
            out.append(f"kb_requests_total{_labels([('tool', tool), ('channel', ch), ('status', st)])} {n}")
        names = sorted({m for m, _ in _hist})
        for name in names:
            head(name, "histogram", {"kb_request_seconds": "API request duration",
                                     "kb_commit_seconds": "store commit duration",
                                     "kb_index_write_seconds": "derived index update duration"}.get(name, name))
            for (m, labels), h in sorted(_hist.items()):
                if m != name:
                    continue
                for i, b in enumerate(BUCKETS):
                    out.append(f"{name}_bucket{_labels([*labels, ('le', b)])} {h[i]}")
                out.append(f"{name}_bucket{_labels([*labels, ('le', '+Inf')])} {h[-1]}")
                out.append(f"{name}_sum{_labels(labels)} {h[-2]:.6f}")
                out.append(f"{name}_count{_labels(labels)} {h[-1]}")
    snaps = []
    for u in users:
        try:
            snaps.append(user_snapshot(u))
        except Exception:                                   # one user's broken store never hides the others
            continue
    gauges = [
        ("kb_ai_tasks_waiting", "AI tasks waiting, by kind",
         lambda s: [((("kind", k),), v["waiting"]) for k, v in s["ai_tasks"].items()]),
        ("kb_ai_task_oldest_seconds", "age of the oldest waiting AI task, by kind",
         lambda s: [((("kind", k),), round(v["oldest_seconds"], 1)) for k, v in s["ai_tasks"].items()]),
        ("kb_messages", "messages by tier", lambda s: [((("tier", k),), v) for k, v in s["messages"].items()]),
        ("kb_backlog_oldest_seconds", "age of the oldest message in the inbox / staged",
         lambda s: [((("tier", t),), round(s[f"{t}_oldest_seconds"], 1)) for t in ("inbox", "staged")
                    if s[f"{t}_oldest_seconds"] is not None]),
        ("kb_job_failed_in_a_row", "a job's failures since its last success",
         lambda s: [((("job", k),), v["failed_in_a_row"]) for k, v in s["jobs"].items()]),
        ("kb_job_runs_total", "job runs recorded", lambda s: [((("job", k),), v["runs"]) for k, v in s["jobs"].items()]),
        ("kb_restore_check_ok", "1 when the last restore check passed", lambda s: [((), int(s["restore_check_ok"]))]),
        ("kb_disk_bytes", "disk used, by area", lambda s: [((("area", a),), n) for a, n in s["disk_bytes"].items()]),
        ("kb_entries", "entries and facts", lambda s: [((("kind", k),), v) for k, v in s["counts"].items()]),
        ("kb_errors_last_day", "failed requests in the last day", lambda s: [((), s["errors_last_day"])]),
        ("kb_server_ai_spent_usd", "spent today on server AI calls (Phase 12)",
         lambda s: [((), s["server_ai_spent_today_usd"])]),
    ]
    for name, help_, rows in gauges:
        head(name, "gauge", help_)
        for s in snaps:
            for labels, v in rows(s):
                out.append(f"{name}{_labels([('user', s['user']), *labels])} {v}")
    head("kb_disk_used_fraction", "gauge", "share of the data volume in use")
    out.append(f"kb_disk_used_fraction {disk_used_fraction():.4f}")
    return "\n".join(out) + "\n"
