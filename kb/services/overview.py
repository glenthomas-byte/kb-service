"""Read tools for the web app (plan 11.3): an overview of one user's memory, entries by type, recorded answers.
Entries come from the entries index (D-039 item 3); answers from their files."""
import base64
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from kb import timeutil
from kb.schema.models import Answer
from kb.services.context import ctx
from kb.services.errors import KbError
from kb.store import entries as entries_mod
from kb.store import files


def _cursor(cursor: str | None) -> int:
    return int(base64.urlsafe_b64decode(cursor.encode()).decode()) if cursor else 0


def _next(start: int, limit: int, total: int) -> str | None:
    nxt = start + limit
    return base64.urlsafe_b64encode(str(nxt).encode()).decode() if nxt < total else None


# ---------------------------------------------------------------- entries
class NodeRow(BaseModel):
    id: str
    type: str
    name: str
    aliases: list[str] = Field(default_factory=list)
    summary: str = ""
    facts: int = 0
    claims: int = 0
    updated_at: Any


class NodesOut(BaseModel):
    nodes: list[NodeRow]
    next_cursor: str | None = None
    total: int
    by_type: dict[str, int]


def list_nodes(user_id: str, type: str | None = None, q: str | None = None, sort: str = "updated", limit: int = 50,
               cursor: str | None = None, context: str | None = None) -> NodesOut:
    """Entries, recently changed first (or by name); `q` keeps those whose name or a nickname contains it;
    `context` keeps one context's (none / "all": every context but the private ones; the owner's entry is in all)."""
    from kb import contexts
    from kb.store import names
    kp = ctx(user_id).kp
    try:
        shown = contexts.view(kp, context)
    except ValueError as e:
        raise KbError("validation", str(e), "ids are in contexts") from None
    me = {h.id for h in names.lookup(kp, "me", {"person"}, ctx(user_id).split)}
    cx = contexts.load(kp)
    picked = cx.canonical(context) if context and context != "all" else None
    if picked and cx.get(picked).parent:          # a compartment (D-056): the entries its messages involve
        inside = contexts.entities_in(kp, cx.account_keys(picked, with_private=True))
        every = [NodeRow(id=i, **r) for i, r in entries_mod.read(kp).items() if i in inside]
    else:
        hidden = (cx.private() - {picked}) if picked else cx.private()
        if picked:
            hidden |= {x.id for x in cx.compartments(picked) if x.private}
        gone = contexts.private_only(kp, cx, hidden)
        every = [NodeRow(id=i, **r) for i, r in entries_mod.read(kp).items()             # D-039 item 3
                 if (i in me or shown(r.get("context"))) and i not in gone]
    from kb.services import key_reach
    r = key_reach.reach(ctx(user_id))                # an app's contexts (D-057 step 4)
    if r.limited:
        ctx_of = {i: x.get("context") for i, x in entries_mod.read(kp).items()}
        every = [e for e in every if r.entity(e.id, ctx_of.get(e.id))]
    by_type: dict[str, int] = {}
    for e in every:
        by_type[e.type] = by_type.get(e.type, 0) + 1
    rows = [e for e in every if (not type or e.type == type) and
            (not q or any(q.casefold() in n.casefold() for n in [e.name, *e.aliases]))]
    if sort == "name":
        rows.sort(key=lambda e: e.name.casefold())
    else:
        rows.sort(key=lambda e: (timeutil.to_utc(datetime.fromisoformat(e.updated_at)), e.id), reverse=True)
    start = _cursor(cursor)
    page = rows[start:start + limit]
    return NodesOut(nodes=page, next_cursor=_next(start, limit, len(rows)), total=len(rows),
                    by_type=dict(sorted(by_type.items())))


# ---------------------------------------------------------------- answers
class AnswerRow(BaseModel):
    id: str
    question: str
    first_line: str
    confidence: float | None = None
    cited: int = 0
    caveats: int = 0
    needs_clarification: str | None = None
    model: str | None = None
    created_at: Any


class AnswersOut(BaseModel):
    answers: list[AnswerRow]
    next_cursor: str | None = None
    total: int


def list_answers(user_id: str, limit: int = 20, cursor: str | None = None, q: str | None = None) -> AnswersOut:
    """Recorded answers, newest first; `q` keeps those whose question or answer contains it."""
    every = [files.read_json(p, Answer) for p in ctx(user_id).kp.record_files("answers")]
    rows = [a for a in every if not q or q.casefold() in (a.question + " " + a.text).casefold()]
    rows.sort(key=lambda a: (timeutil.to_utc(a.created_at), a.id), reverse=True)
    start = _cursor(cursor)
    page = [AnswerRow(id=a.id, question=a.question, first_line=a.text.strip().split("\n")[0][:240],
                      confidence=a.confidence, cited=len(a.cited), caveats=len(a.caveats),
                      needs_clarification=a.needs_clarification, model=a.model, created_at=a.created_at)
            for a in rows[start:start + limit]]
    return AnswersOut(answers=page, next_cursor=_next(start, limit, len(rows)), total=len(rows))


# ---------------------------------------------------------------- overview
class OverviewOut(BaseModel):
    user: str
    entries: dict[str, int]                  # by type
    facts: int
    events: int
    messages: dict[str, int]                 # by stage: inbox, staged, archive
    waiting: dict[str, int]                  # open items for the owner, by flag ("total" too)
    unconfirmed_claims: int
    ai_tasks: dict[str, dict[str, int]]      # by kind and status
    jobs: dict[str, dict]
    backups: dict[str, Any]
    connectors: dict[str, Any]               # available, configured {name: {scopes, every_minutes}}, last_runs
    contexts: dict[str, Any] = {}            # live, archived, new accounts to confirm (D-044)
    schema_version: str
    encryption_warning: str | None = None     # the data folder not on an encrypted volume (plan 13.6)
    memory_encryption: dict[str, Any] = {}    # this memory's own encryption (D-060): mode, key service, reachable


def _contexts(c) -> dict[str, Any]:
    from kb import contexts
    cx = contexts.load(c.kp)
    live = cx.live()
    return {"live": [x.id for x in live if not x.archived], "archived": [x.id for x in live if x.archived],
            "to_confirm": len(cx.to_confirm)}


def overview(user_id: str) -> OverviewOut:
    from kb.connectors import base as connectors_mod
    from kb.content import store as content_store
    from kb.jobs import backup, registry
    from kb.services.review import pending
    from kb.store import manifest as manifest_mod
    from kb import config, encryption
    from kb.tasks import queue
    c = ctx(user_id)
    m = manifest_mod.load(c.kp)
    cm = content_store.load_manifest(c.cp)
    p = pending(user_id, limit=1)
    bks = backup.list_backups(user_id)
    runs = [j for j in cm.jobs if j.name.startswith("connector ")]
    last_runs: dict[str, Any] = {}
    for j in runs:
        last_runs[j.name.removeprefix("connector ")] = {"at": timeutil.iso(j.ended_at or j.started_at),
                                                       "outcome": j.outcome, "detail": j.detail}
    counts = m.counts or {}
    return OverviewOut(
        user=user_id,
        entries={k: v for k, v in sorted(counts.items()) if k not in ("links", "events", "runs")},
        facts=counts.get("links", 0), events=counts.get("events", 0),
        messages=dict(cm.tiers), waiting={"total": p.totals["open"], **p.totals["by_flag"]},
        unconfirmed_claims=p.totals["unconfirmed_claims"], ai_tasks=queue.summary(user_id),
        jobs=registry.status(user_id),
        backups={"count": len(bks), "latest": bks[-1].name if bks else None},
        connectors={"available": connectors_mod.names(), "configured": connectors_mod.settings(c.cp),
                    "last_runs": last_runs},
        contexts=_contexts(c),
        schema_version=c.schema.schema_version,
        encryption_warning=encryption.warning(str(config.users_root())),
        memory_encryption=_memory_encryption(user_id))


def _memory_encryption(user_id: str) -> dict[str, Any]:
    from kb.crypt import datakeys, lockedfolder
    try:
        return {**datakeys.status(user_id), "locked_folder": lockedfolder.state(user_id)}
    except Exception as e:                       # Status never fails over this
        return {"mode": "unknown", "problem": f"{type(e).__name__}: {e}"}
