"""Connector framework (plan 3.7): a connector only fetches; this module does the rest.

- Pull: `run(user, name, scope)` asks the connector for pages after the saved cursor, sends each page through the
  ingest path (interactive=False: triage tasks wait in the queue) and advances the cursor only after the page is
  stored. A failure keeps the cursor where it was and is recorded as a job.
- Push: a client that fetched items itself (e.g. Claude Code through its own Slack connection) sends them with
  `push(user, key, items, cursor)` — the same path, with the same cursor rule.
- Accounts (D-044): pushed items carry the account they came through (email:glen@acme.com); a pull's account is
  the import source itself ("mbox:acme-takeout.mbox"). The account decides the message's context.
- Cursors live in content/manifest.json → cursors["<connector>:<scope>"] (truth, not rebuildable); last runs in
  cursors["run:<connector>:<scope>"]. Per-user schedules in content/connectors.json:
  {"<connector>": {"scopes": ["…"], "every_minutes": 60}}. Credentials never live in user folders."""
from datetime import timedelta
from typing import Protocol

from pydantic import BaseModel, Field

from kb import timeutil, trace
from kb.content.layout import ContentPaths
from kb.ingest.raw import RawItem
from kb.schema.models import ContentManifest, JobRecord
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.store import files

MAX_PAGES = 20                     # per run; the next run continues from the cursor
PAGE_MAX = 500                     # = ingest MAX_BATCH


class Connector(Protocol):
    name: str

    def pull(self, user_id: str, scope: str, cursor: str | None) -> tuple[list[RawItem], str | None]:
        """One page of items after `cursor`, and the cursor after them. An empty page means nothing more now.
        It may also return a third value, a function called with the page's stored items (IngestOut.items) once
        they are stored — e.g. timeline events for calendar entries (Phase 8)."""
        ...


_REGISTRY: dict[str, Connector] = {}


def register(c: Connector) -> None:
    _REGISTRY[c.name] = c


def get(name: str) -> Connector:
    _load()
    if name not in _REGISTRY:
        raise KbError("not_found", f"no connector called {name!r}", f"known: {', '.join(sorted(_REGISTRY)) or 'none'}")
    return _REGISTRY[name]


def names() -> list[str]:
    _load()
    return sorted(_REGISTRY)


def _load() -> None:
    import kb.connectors.file  # noqa: F401  (registers "file")
    import kb.connectors.importers  # noqa: F401  (registers "mbox", "ics", "transcript", "vcard")


class RunOut(BaseModel):
    connector: str
    scope: str
    pages: int = 0
    stored: int = 0
    duplicates: int = 0
    triage_tasks_waiting: int = 0
    cursor_before: str | None = None
    cursor_after: str | None = None
    more: bool = False             # stopped at MAX_PAGES; the next run continues
    error: str | None = None


# ---------------------------------------------------------------- cursors
def cursor_key(name: str, scope: str) -> str:
    return f"{name}:{scope}"


def get_cursor(cp: ContentPaths, key: str) -> str | None:
    return files.read_json(cp.manifest, ContentManifest).cursors.get(key)


def set_cursor(cp: ContentPaths, key: str, value: str | None, *, never_back: bool = False) -> str | None:
    """Save a cursor (under the content lock). never_back: keep the later of old and new (comparable strings, e.g.
    Slack timestamps), so a client re-sending older items cannot move it backwards."""
    with files.UserLock(cp.root):
        m = files.read_json(cp.manifest, ContentManifest)
        old = m.cursors.get(key)
        if value is None or (never_back and old is not None and _later(old, value) == old):
            return old
        m.cursors = {**m.cursors, key: value}
        files.write_json(cp.manifest, m)
        return value


def _later(a: str, b: str) -> str:
    try:
        return a if float(a) >= float(b) else b
    except ValueError:
        return max(a, b)


def _record(cp: ContentPaths, name: str, started, outcome: str, detail: str) -> None:
    with files.UserLock(cp.root):
        m = files.read_json(cp.manifest, ContentManifest)
        m.jobs = [*m.jobs, JobRecord(name=f"connector {name}", started_at=started, ended_at=timeutil.now_utc(),
                                     outcome=outcome, detail=detail[:500])][-100:]
        files.write_json(cp.manifest, m)


# ---------------------------------------------------------------- push and pull
def with_account(items: list[RawItem], account: str | None) -> list[RawItem]:
    """Items stamped with the account they came through (its context, D-044), unless they carry their own. An item a
    routing rule filed under a context keeps that context and still gets the account (D-056)."""
    if not account:
        return items
    return [it if it.account else it.model_copy(update={"account": account}) for it in items]


def push(user_id: str, key: str, items: list[RawItem], cursor: str | None, *, never_back: bool = True,
         account: str | None = None) -> dict:
    """Store items a client fetched itself, then save its cursor (not saved if storing fails)."""
    from kb.services.ingest import ingest
    c = ctx(user_id)
    items = with_account(items, account)
    out = {"stored": 0, "duplicates": 0, "triage_tasks_waiting": 0, "secrets_removed": 0, "not_stored": 0,
           "items": [], "notes": []}
    for i in range(0, len(items), PAGE_MAX):
        o = ingest(user_id, items[i:i + PAGE_MAX], interactive=False, by="import")
        out["stored"] += o.stored
        out["duplicates"] += o.duplicates
        out["triage_tasks_waiting"] += o.triage_tasks_waiting
        out["secrets_removed"] += o.secrets_removed
        out["not_stored"] += o.not_stored
        out["items"] += o.items
        out["notes"] += o.notes
    out["cursor"] = set_cursor(c.cp, key, cursor, never_back=never_back)
    return out


def run(user_id: str, name: str, scope: str, max_pages: int = MAX_PAGES) -> RunOut:
    from kb.services.ingest import ingest
    c = ctx(user_id)
    conn = get(name)
    key = cursor_key(name, scope)
    r = RunOut(connector=name, scope=scope, cursor_before=get_cursor(c.cp, key))
    started = timeutil.now_utc()
    cursor = r.cursor_before
    with trace.step("pipeline", f"connector {name}: pull {scope}", cursor=cursor) as st:
        try:
            while r.pages < max_pages:
                page = conn.pull(user_id, scope, cursor)
                items, nxt, then = page if len(page) == 3 else (*page, None)
                items = with_account(items, key)                  # the import source is the account
                if items:
                    stored = []
                    for i in range(0, len(items), PAGE_MAX):
                        o = ingest(user_id, items[i:i + PAGE_MAX], interactive=False, by="import")
                        r.stored, r.duplicates = r.stored + o.stored, r.duplicates + o.duplicates
                        r.triage_tasks_waiting += o.triage_tasks_waiting
                        stored += o.items
                    if then is not None:
                        then(stored)
                r.pages += 1
                if nxt is not None and nxt != cursor:
                    cursor = set_cursor(c.cp, key, nxt)          # only after the page is stored
                if not items:
                    break
            else:
                r.more = True
        except Exception as e:                                     # the cursor stays at the last stored page
            r.error = f"{type(e).__name__}: {e}"[:300]
        r.cursor_after = get_cursor(c.cp, key)
        set_cursor(c.cp, f"run:{key}", timeutil.iso(started))
        _record(c.cp, name, started, "failed" if r.error else "ok",
                f"{scope}: {r.pages} page(s), {r.stored} stored, {r.duplicates} duplicate(s)"
                + (f"; error: {r.error}" if r.error else ""))
        st["output"] = r.model_dump()
        st["summary"] = r.error or f"{r.stored} stored, {r.duplicates} duplicate(s)"
    return r


# ---------------------------------------------------------------- schedule (called by the sweep)
def settings(cp: ContentPaths) -> dict:
    p = cp.root / "connectors.json"
    return files.read_json(p) if p.exists() else {}


def run_due(user_id: str, now=None) -> list[RunOut]:
    c = ctx(user_id)
    now = now or timeutil.now_utc()
    cursors = files.read_json(c.cp.manifest, ContentManifest).cursors
    out = []
    for name, conf in sorted(settings(c.cp).items()):
        every = timedelta(minutes=int(conf.get("every_minutes", 60)))
        for scope in conf.get("scopes", []):
            last = cursors.get(f"run:{cursor_key(name, scope)}")
            if last is None or timeutil.to_utc(_parse(last)) + every <= now:
                out.append(run(user_id, name, scope))
    return out


def _parse(iso: str):
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))
