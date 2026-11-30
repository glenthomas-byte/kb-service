"""Sources and /memsync (D-053): what the owner wants pulled into the memory, and the sync runs that pull it.

  knowledge/sources.json   the owner's sources (truth, in git): Slack, Gmail, Calendar or a general source, each with
                           its settings, where to start (everything by default), paused or not, and the position each
                           part reached (written by the sync as it goes).
  sync.json                the current / last sync run (state, not history): its id, start, a stop request, finish.

The memory never reads a source itself: any AI app reads it with its own connection and stores what it finds
(`store`), then does the waiting AI tasks — the steps the `memsync` prompt lays out. `/memstop` (or the web's Stop
button) sets the stop flag; the run sees it in the reply to its next call that carries `sync_run`, and while it is
set the memory takes no more pulled messages and hands out no more tasks for that run.

Server access (sign-ins for scheduled runs on a server later) is a placeholder only: nothing is accepted or stored."""
import re
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, Field

from kb import timeutil
from kb.content import store as content_store
from kb.ids import uuid7
from kb.services.context import ctx
from kb.services.errors import KbError, not_found
from kb.store import files

SourceType = Literal["slack", "gmail", "calendar", "general"]
STALE = timedelta(hours=12)                      # a run not finished after this is no longer counted as running
START = re.compile(r"^(all|\d{4}-\d{2}-\d{2})$")

# The settings each built-in type takes; a general source says in words what to read.
SETTINGS = {
    "slack": {"workspace": "the workspace, e.g. acme.slack.com",
              "channels": "channel names to read, e.g. ['#cdm_support', '#pricing']"},
    "gmail": {"account": "the email address, e.g. me@acme.com",
              "labels": "labels to read (empty: the inbox)",
              "query": "an extra Gmail search, e.g. 'from:boss@acme.com' (optional)",
              "skip": "what to leave out, e.g. ['newsletters', 'notifications', 'receipts']"},
    "calendar": {"account": "the calendar account, e.g. me@acme.com",
                 "calendars": "calendars to read (empty: the main one)"},
    "general": {"what": "what to read, in plain words, e.g. 'issues and comments in Jira project CDM'",
                "label": "the source label stored with each item, e.g. 'jira'"},
}
LISTS = {"channels", "labels", "skip", "calendars"}


# ---------------------------------------------------------------- routing rules (D-056)
RULE_FIELDS = {"from": "sender: an address, a name or a domain (@acme.com)",
               "to": "a recipient (to / cc): an address, a name or a domain",
               "label": "a Gmail label",
               "channel": "a Slack channel, e.g. #legal",
               "subject": "words or phrases in the subject (any of them)",
               "text": "words or phrases in the subject or text (any of them)"}


class Rule(BaseModel):
    """When every condition given holds (each: any of its values), file the item under `context`."""
    id: str
    when: dict[str, list[str]]
    context: str


def _hit(value: str, hay: str) -> bool:
    return bool(re.search(r"(?<!\w)" + re.escape(value.strip()) + r"(?!\w)", hay, re.I)) if value.strip() else False


def _person_hit(value: str, people: list[dict]) -> bool:
    v = value.strip().lower()
    for p in people:
        email = (p.get("email") or "").lower()
        if v.startswith("@") and email.endswith(v):
            return True
        if v and (v == email or v == (p.get("handle") or "").lower() or _hit(v, p.get("name") or "")):
            return True
        if v and "@" not in v and "." in v and email.endswith("@" + v):
            return True
    return False


def rule_matches(r: Rule, f: dict) -> bool:
    """f: {from: [people], to: [people], labels: [...], channel: str, subject: str, text: str}."""
    for k, values in r.when.items():
        values = [v for v in values if v and v.strip()]
        if not values:
            continue
        if k == "from" and not any(_person_hit(v, f.get("from") or []) for v in values):
            return False
        if k == "to" and not any(_person_hit(v, f.get("to") or []) for v in values):
            return False
        if k == "label" and not ({v.strip().lower() for v in values} & {x.lower() for x in f.get("labels") or []}):
            return False
        if k == "channel" and not any(v.strip().lstrip("#").lower() == (f.get("channel") or "").lstrip("#").lower()
                                      for v in values):
            return False
        if k == "subject" and not any(_hit(v, f.get("subject") or "") for v in values):
            return False
        if k == "text" and not any(_hit(v, (f.get("subject") or "") + "\n" + (f.get("text") or "")) for v in values):
            return False
    return True


def route(rules: list[Rule], f: dict) -> tuple[str | None, list[str]]:
    """The first matching rule's context (none: the connector's default), and the others that matched too."""
    hits = [r for r in rules if rule_matches(r, f)]
    if not hits:
        return None, []
    return hits[0].context, [r.context for r in hits[1:] if r.context != hits[0].context]


def _people(ps) -> list[dict]:
    out = []
    for p in ps or []:
        if p is None:
            continue
        d = p.model_dump() if hasattr(p, "model_dump") else dict(p)
        out.append({"name": d.get("name"), "email": d.get("email"), "handle": d.get("handle")})
    return out


def fields_of_item(m) -> dict:
    """Rule fields of a message being stored (store's MessageItem)."""
    return {"from": _people([m.sender]), "to": _people([*m.to, *m.cc]), "labels": list(m.labels or []),
            "channel": m.channel_name or m.channel or "", "subject": m.subject or "", "text": m.text}


def fields_of_stored(s) -> dict:
    """Rule fields of a stored message (labels are not kept, so label rules cannot apply to stored ones)."""
    first = (s.text.split("\n", 1)[0] if s.text else "")
    head = re.match(r"^\[#([^\]]+)\] thread started", first)
    subj = first[len("[email] "):] if first.startswith("[email] ") else ""
    return {"from": _people([s.author]), "to": _people(s.participants), "labels": [],
            "channel": head.group(1) if head else "", "subject": subj, "text": s.text}


class ServerAccess(BaseModel):
    """Placeholder (D-053 item 5): sign-ins for scheduled runs on a server later. Nothing is stored yet."""
    status: Literal["not_connected"] = "not_connected"
    needed_for: str = "scheduled runs on the server (later); not needed for /memsync from an AI app"


class Source(BaseModel):
    id: str
    type: SourceType
    name: str
    context: str | None = None                   # the owner's context everything it brings is filed under (D-055)
    settings: dict[str, Any] = Field(default_factory=dict)
    start: str = "all"                           # how far back the first pull goes: all, or a date YYYY-MM-DD
    paused: bool = False
    positions: dict[str, str] = Field(default_factory=dict)   # where each part reached (channel → last ts, …)
    rules: list[Rule] = Field(default_factory=list)           # routing rules, first match wins (D-056)
    last_pulled_at: Any = None
    server_access: ServerAccess = Field(default_factory=ServerAccess)
    created_at: Any = None
    updated_at: Any = None


class Sources(BaseModel):
    sources: list[Source] = Field(default_factory=list)


class SourcesOut(BaseModel):
    sources: list[Source]
    cursors: dict[str, str] = Field(default_factory=dict)      # positions the memory keeps itself (email, Slack …)
    types: dict[str, dict[str, str]] = SETTINGS
    contexts: list[dict[str, Any]] = Field(default_factory=list)   # the owner's contexts, to choose from
    rule_fields: dict[str, str] = RULE_FIELDS
    applied: dict[str, int] | None = None                    # after apply_rules: checked, refiled, …
    how_to: str = ("Sources are what the owner wants pulled into memory, each filed under one of the owner's "
                   "contexts. Add or change one with source_change. "
                   "`start` is how far back the first pull goes (all, or YYYY-MM-DD). To pull them all and process "
                   "what was pulled, run the memsync prompt.")


# ---------------------------------------------------------------- the sources file
def _path(kp):
    return kp.root / "sources.json"


def _load(kp) -> Sources:
    p = _path(kp)
    return files.read_json(p, Sources) if p.exists() else Sources()


def _save(kp, s: Sources, message: str) -> None:
    from kb.store import git
    p = _path(kp)
    files.write_json(p, s.model_dump(mode="json"))
    git.commit(kp.root, message, [p])


def _cursors(user_id: str) -> dict[str, str]:
    c = ctx(user_id)
    keep = ("slack:", "email:", "calendar:")
    return {k: v for k, v in content_store.load_manifest(c.cp).cursors.items() if k.startswith(keep)}


def list_sources(user_id: str) -> SourcesOut:
    from kb import contexts
    c = ctx(user_id)
    cx = contexts.load(c.kp)
    return SourcesOut(sources=_load(c.kp).sources, cursors=_cursors(user_id),
                      contexts=[{"id": x.id, "name": x.name, "label": cx.label(x.id), "private": x.private,
                                 "parent": x.parent} for x in cx.choosable()])


def apply_rules(user_id: str, source_id: str | None) -> dict[str, int]:
    """Re-file this connector's stored messages by its rules (D-056 item 7): a message a rule matches goes to that
    rule's context, one no rule matches to the connector's default. Noise is not looked at; label rules cannot apply
    to stored messages (labels are not kept)."""
    from kb import contexts
    from kb.content import sources as src_mod
    from kb.content.store import ContentCommitSet, commit_content
    from kb.services.context import embedder
    c = ctx(user_id)
    src = next((x for x in _load(c.kp).sources if x.id == source_id), None)
    if src is None:
        raise not_found(f"source {source_id}", "list them with sources")
    key = _account_key(src.type, src.settings)
    if not key:
        raise KbError("validation", f"{src.name}'s stored messages cannot be found by an account",
                      "rules apply to what it brings from now on")
    cx = contexts.load(c.kp)
    words = content_store.text_index(c.cp)
    values = [key] + [contexts.NAMED + x.id for x in cx.contexts]          # routed ones are indexed by context
    ids = list(dict.fromkeys(h.source_id for h in words.search(None, accounts=values, limit=max(words.count(), 1))))
    out = {"checked": 0, "refiled": 0, "label_rules_skipped": sum(1 for r in src.rules if "label" in r.when)}
    put = []
    rules = [r for r in src.rules if "label" not in r.when]
    for sid in ids:
        try:
            s = src_mod.load(c.cp, sid)
        except KeyError:
            continue
        if (s.account or "").lower() != key:
            continue
        out["checked"] += 1
        target = route(rules, fields_of_stored(s))[0] or src.context or cx.of_source(s.account)
        target = cx.canonical(target)
        if target != cx.of_message(s.account, s.context):
            put.append(s.model_copy(update={"context": None if target == cx.of_source(s.account) else target}))
    if put:
        commit_content(ContentCommitSet(user_id=user_id, reason=f"rules of {src.name} applied", by="user",
                                        sources_put=put), embedder=embedder())
    out["refiled"] = len(put)
    return out


# The account key a source files under, as `store` and ingest see it (D-055): known at setup for these types.
def _account_key(type_: str, settings: dict) -> str | None:
    from kb import contexts
    if type_ == "slack":
        return contexts.account_key("slack", settings.get("workspace"))
    if type_ == "gmail":
        return contexts.account_key("email", settings.get("account"))
    if type_ == "calendar":
        return contexts.account_key("calendar", settings.get("account"))
    return None


def _context(user_id: str, cid: str | None) -> str:
    from kb import contexts
    cx = contexts.load(ctx(user_id).kp)
    if not cid and len(cx.choosable()) == 1:                  # only one to choose from
        return cx.choosable()[0].id
    if not cid or not cx.get(cid.strip().lower()):
        raise KbError("validation", "a connector needs one of the owner's contexts",
                      "contexts: " + cx.menu() + " (the owner can add one on the Connectors page)")
    return cx.canonical(cid.strip().lower())


def _check_account(user_id: str, src: "Source") -> None:
    """Refuse a context that the source's account is already filed elsewhere from (before anything is saved)."""
    from kb import contexts
    key = _account_key(src.type, src.settings)
    have = contexts.load(ctx(user_id).kp).for_account(key) if key else None
    if have is not None and src.context and have != src.context:
        raise KbError("conflict", f"{key} is already filed under {have}",
                      f"choose {have} for this connector, or join {have} into {src.context} on the Connectors page")


def _file_account(user_id: str, src: "Source") -> None:
    """Put the source's account under its context, unless it is already filed elsewhere (then say so)."""
    from kb import contexts
    from kb.services.contexts import follow_accounts
    key = _account_key(src.type, src.settings)
    if not key or not src.context:
        return
    c = ctx(user_id)
    have = contexts.load(c.kp).for_account(key)
    if have is None:
        contexts.change(c.kp, src.context, accounts=[key])
        follow_accounts(user_id, [key], src.context)
    elif have != src.context:
        raise KbError("conflict", f"{key} is already filed under {have}",
                      f"choose {have} for this connector, or join {have} into {src.context} on the Connectors page")


def _clean_settings(type_: str, settings: dict | None) -> dict:
    allowed = SETTINGS[type_]
    out = {}
    for k, v in (settings or {}).items():
        if k not in allowed:
            raise KbError("validation", f"{type_} has no setting {k!r}",
                          f"{type_} settings: " + ", ".join(f"{a} ({d})" for a, d in allowed.items()))
        if k in LISTS:
            v = [str(x).strip() for x in (v if isinstance(v, list) else [v]) if str(x).strip()]
        elif v is not None:
            v = str(v).strip()
        out[k] = v
    if type_ == "slack":
        out["channels"] = [c if c.startswith("#") or re.match(r"^[CG][A-Z0-9]{6,}$", c) else "#" + c
                           for c in out.get("channels", [])]
    return out


def _clean_rule(user_id: str, rule: dict | None) -> Rule:
    from kb import contexts
    rule = rule or {}
    when = {}
    for k, v in (rule.get("when") or {}).items():
        if k not in RULE_FIELDS:
            raise KbError("validation", f"a rule has no condition {k!r}",
                          "conditions: " + ", ".join(f"{a} ({d})" for a, d in RULE_FIELDS.items()))
        vals = [str(x).strip() for x in (v if isinstance(v, list) else [v]) if str(x).strip()]
        if vals:
            when[k] = vals
    if not when:
        raise KbError("validation", "a rule needs at least one condition", "e.g. {from: ['lawyer@smithlaw.com']}")
    cx = contexts.load(ctx(user_id).kp)
    cid = (rule.get("context") or "").strip().lower()
    if not cx.get(cid):
        raise KbError("validation", f"no context called {cid!r}", "the owner's contexts: " + cx.menu())
    return Rule(id=uuid7(), when=when, context=cx.canonical(cid))


def change_source(user_id: str, action: Literal["add", "update", "pause", "resume", "remove", "rule_add",
                                                "rule_remove", "rule_up", "rule_down", "apply_rules"],
                  id: str | None = None, type: str | None = None, name: str | None = None,
                  settings: dict | None = None, start: str | None = None,
                  server_access: dict | None = None, context: str | None = None,
                  rule: dict | None = None, rule_id: str | None = None) -> SourcesOut:
    """Add, change, pause, resume or remove a source. Sign-ins are not accepted (placeholder only)."""
    if server_access:
        raise KbError("validation", "server sign-ins are not stored yet",
                      "they are only needed for scheduled runs on a server, which come later (D-053)")
    if start is not None and not START.match(start):
        raise KbError("validation", f"start {start!r} is not 'all' or a date", "use all, or YYYY-MM-DD")
    c = ctx(user_id)
    now = timeutil.now_utc()
    if action == "apply_rules":
        out = list_sources(user_id)
        out.applied = apply_rules(user_id, id)
        return out
    new_rule = _clean_rule(user_id, rule) if action == "rule_add" else None
    want = _context(user_id, context) if action == "add" or context is not None else None
    touched = None
    with files.UserLock(c.kp.root):
        s = _load(c.kp)
        if action == "add":
            if type not in SETTINGS:
                raise KbError("validation", f"unknown source type {type!r}", "type is one of " + ", ".join(SETTINGS))
            if not (name or "").strip():
                raise KbError("validation", "a source needs a name", "e.g. 'Work Slack' or 'Jira – CDM'")
            if type == "general" and not (settings or {}).get("what"):
                raise KbError("validation", "a general source needs `what`: what to read, in plain words")
            src = Source(id=uuid7(), type=type, name=name.strip(), context=want,
                         settings=_clean_settings(type, settings), start=start or "all", created_at=now,
                         updated_at=now)
            _check_account(user_id, src)
            s.sources.append(src)
            touched = src
            _save(c.kp, s, f"sources: add {src.name}")
        else:
            src = next((x for x in s.sources if x.id == id), None)
            if src is None:
                raise not_found(f"source {id}", "list them with sources")
            if action == "remove":
                s.sources = [x for x in s.sources if x.id != id]
            elif action == "rule_add":
                src.rules.append(new_rule)
                src.updated_at = now
            elif action in ("rule_remove", "rule_up", "rule_down"):
                i = next((k for k, r in enumerate(src.rules) if r.id == rule_id), None)
                if i is None:
                    raise not_found(f"rule {rule_id}", "the connector's rules are listed with sources")
                if action == "rule_remove":
                    src.rules.pop(i)
                else:
                    j = i - 1 if action == "rule_up" else i + 1
                    if 0 <= j < len(src.rules):
                        src.rules[i], src.rules[j] = src.rules[j], src.rules[i]
                src.updated_at = now
            elif action in ("pause", "resume"):
                src.paused, src.updated_at = action == "pause", now
            else:
                if name is not None:
                    src.name = name.strip() or src.name
                if settings is not None:
                    src.settings = _clean_settings(src.type, {**src.settings, **settings})
                if start is not None:
                    src.start = start
                if want is not None:
                    src.context = want
                _check_account(user_id, src)
                touched = src
                src.updated_at = now
            _save(c.kp, s, f"sources: {action} {src.name}")
    if touched is not None:
        _file_account(user_id, touched)                      # outside the lock: contexts take it themselves
    return list_sources(user_id)


# ---------------------------------------------------------------- sync runs
class SyncState(BaseModel):
    run_id: str | None = None
    started_at: Any = None
    by: str | None = None                        # which app said it ran it (free text)
    stop_requested: bool = False
    stop_requested_at: Any = None
    finished_at: Any = None
    summary: dict[str, Any] = Field(default_factory=dict)     # what the app reported at the end
    counts: dict[str, int] = Field(default_factory=dict)      # what the memory counted: stored, tasks done …


class SyncOut(BaseModel):
    running: bool
    state: SyncState
    sources: list[Source] = Field(default_factory=list)       # on start: the active sources, with positions
    cursors: dict[str, str] = Field(default_factory=dict)
    note: str = ""


def _sync_path(kp):
    return kp.root.parent / "sync.json"


def _sync(kp) -> SyncState:
    p = _sync_path(kp)
    return files.read_json(p, SyncState) if p.exists() else SyncState()


def _running(st: SyncState) -> bool:
    if not st.run_id or st.finished_at:
        return False
    started = st.started_at if isinstance(st.started_at, datetime) else timeutil.parse(st.started_at)
    return timeutil.now_utc() - timeutil.to_utc(started) < STALE


def sync_status(user_id: str) -> SyncOut:
    st = _sync(ctx(user_id).kp)
    note = ("a stop was requested: finish the task in hand, call sync with action finish, and stop"
            if st.stop_requested and _running(st) else "")
    return SyncOut(running=_running(st), state=st, note=note)


def sync(user_id: str, action: Literal["start", "progress", "finish", "stop", "status"], run_id: str | None = None,
         source_id: str | None = None, positions: dict[str, str] | None = None, summary: dict | None = None,
         by: str | None = None) -> SyncOut:
    """One tool for the sync's life: start (clears a stop, returns the sources to pull), progress (a source's new
    positions), finish (the app's summary), stop (/memstop), status."""
    c = ctx(user_id)
    if action == "status":
        return sync_status(user_id)
    now = timeutil.now_utc()
    with files.UserLock(c.kp.root):
        st = _sync(c.kp)
        if action == "start":
            if _running(st) and not st.stop_requested:
                raise KbError("conflict", f"a sync is already running (started {str(st.started_at)[:16]})",
                              "let it finish, or stop it with /memstop first")
            st = SyncState(run_id=uuid7(), started_at=now, by=(by or "")[:80] or None,
                           counts={"waiting_at_start": _waiting(user_id)})
        elif action == "stop":
            if not _running(st):
                return SyncOut(running=False, state=st, note="no sync is running")
            st.stop_requested, st.stop_requested_at = True, now
        else:
            if not run_id or run_id != st.run_id:
                raise KbError("validation", "unknown sync run", "use the run_id that sync start returned")
            if action == "progress":
                if not source_id:
                    raise KbError("validation", "progress needs source_id and positions")
                s = _load(c.kp)
                src = next((x for x in s.sources if x.id == source_id), None)
                if src is None:
                    raise not_found(f"source {source_id}", "list them with sources")
                src.positions = {**src.positions, **{str(k): str(v) for k, v in (positions or {}).items()}}
                src.last_pulled_at = now
                _save(c.kp, s, f"sources: {src.name} pulled")
            elif action == "finish":
                st.finished_at, st.summary = now, dict(summary or {})
                st.counts = {**st.counts, "waiting_at_end": _waiting(user_id)}
        files.write_json(_sync_path(c.kp), st.model_dump(mode="json"))
    out = SyncOut(running=_running(st), state=st)
    if action == "start":
        out.sources = [x for x in _load(c.kp).sources if not x.paused]
        out.cursors = _cursors(user_id)
        out.note = (f"Sync {st.run_id} started: pull each source until nothing new is left, passing sync_run and "
                    "the source's context to store and sync_run to next_tasks, then process the waiting tasks, "
                    "then call sync finish. A source without a context is skipped: ask the owner to set one.")
    elif action == "stop":
        out.note = "Stop requested: the running sync stops after the task in hand."
    return out


def _waiting(user_id: str) -> int:
    from kb.services.tasks import waiting_by_kind
    return sum(waiting_by_kind(user_id).values())


def check_run(user_id: str, run_id: str | None) -> None:
    """Called by store and next_tasks when a call is part of a sync: refuse once the owner asked it to stop."""
    if not run_id:
        return
    st = _sync(ctx(user_id).kp)
    if run_id != st.run_id:
        raise KbError("validation", "unknown sync run", "use the run_id that sync start returned")
    if st.stop_requested:
        raise KbError("conflict", "the owner stopped this sync",
                      "stop now: call sync with action finish and this run_id, and tell the user what was done")
    if st.finished_at:
        raise KbError("conflict", "this sync has finished", "start a new one with sync start")
