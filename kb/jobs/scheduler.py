"""Scheduler (plan 3.6): APScheduler inside the server process. `kb serve` turns it on (KB_SCHEDULER=1);
`--no-scheduler` and tests leave it off. One job sweeps every user in turn every `sweep.every_minutes`; one run at a
time (a slow sweep is never overlapped), the first shortly after start."""
import os
from datetime import timedelta

from apscheduler.schedulers.background import BackgroundScheduler

from kb import config, timeutil
from kb.logging import get_logger
from kb.services.errors import KbError

log = get_logger(__name__)
FIRST_RUN_SECONDS = 30


def users() -> list[str]:
    """Every initialised user (has both areas)."""
    root = config.users_root()
    if not root.exists():
        return []
    from kb.jobs.backup import SCRATCH_PREFIX
    from kb.store.layout import content_dir, user_root
    from kb.crypt.lockedfolder import locked_users
    names = {p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")} | set(locked_users())
    out = []
    for name in sorted(names):
        if name.startswith((SCRATCH_PREFIX, "quality-")) or name.endswith(".sparsebundle"):   # scratch, images
            continue
        try:                                     # a locked memory opens here (D-060); its key service may be away
            if (user_root(name) / "knowledge").is_dir() and (content_dir(name) / "manifest.json").exists():
                out.append(name)
        except KbError as e:
            log.warning("memory not opened", user=name, error=e.message)
    return out


def sweep_all() -> dict[str, str]:
    from kb.jobs.sweep import sweep
    out = {}
    for u in users():
        try:
            r = sweep(u)
            out[u] = "ok" if not r.errors else f"{len(r.errors)} part(s) failed"
            log.info("sweep", user=u, triage_tasks_created=r.triage_tasks_created, moved_on=r.moved_on_unsorted,
                     errors=len(r.errors))
        except Exception as e:                        # one user's failure never stops the others
            out[u] = f"failed: {type(e).__name__}"
            log.error("sweep failed", user=u, error=f"{type(e).__name__}: {e}")
    return out


def enabled() -> bool:
    return os.environ.get("KB_SCHEDULER") == "1"


def start() -> BackgroundScheduler:
    minutes = int(config.get("sweep", "every_minutes", default=15))
    s = BackgroundScheduler(timezone="UTC", job_defaults={"coalesce": True, "max_instances": 1})
    s.add_job(sweep_all, "interval", minutes=minutes, id="sweep",
              next_run_time=timeutil.now_utc() + timedelta(seconds=FIRST_RUN_SECONDS))
    from kb.tasks import server
    if server.provider_name():                    # Phase 12: the server does the AI tasks configured for it
        s.add_job(server.work_all, "interval", minutes=1, id="server_ai",
                  next_run_time=timeutil.now_utc() + timedelta(seconds=FIRST_RUN_SECONDS + 15))
    s.start()
    log.info("scheduler started", sweep_every_minutes=minutes, server_ai=server.provider_name())
    return s


def mount(app) -> None:
    """Start with the app and stop with it, when enabled."""
    inner = app.router.lifespan_context

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def lifespan(a):
        from kb import encryption
        warn = encryption.warning(str(config.users_root()))
        if warn:
            log.warning("encryption", detail=warn)
        s = start() if enabled() else None
        try:
            async with inner(a) as state:
                yield state
        finally:
            if s is not None:
                s.shutdown(wait=True)                 # a sweep in progress finishes first (plan 13.5)

    app.router.lifespan_context = lifespan
