"""Contexts (D-044): the parts of the owner's life kept apart in one memory — `personal` (permanent) and one per job.

A context is decided by the **account** a message came through (an email address, a calendar, a Slack workspace, an
import source), never tagged by hand; email domains can be listed under a context too (acme.com → acme). A message's
account is kept on it, so moving an account to another context needs no rewrite: the context is looked up from the
account. An account seen for the first time is placed by a rule (context_for: a company email address or a Slack
workspace → a context of its own; anything else → the default) and listed for the owner to confirm once; joining a
context into another records the old id as merged into the other.

Entries belong to the context they first appeared in (Entity.context; none = the default); moving an account
also moves the entries seen only in its messages (services.contexts.follow_accounts). Matching, merging and
duplicate checks stay within a context; across contexts entries are linked as the same person (a confirmed same_as
identity link), never merged. Questions cover every context unless narrowed; archived contexts are left out of
normal questions.

knowledge/contexts.json (truth, in git):
  {"default": "personal",
   "contexts": [{"id", "name", "permanent", "accounts": ["email:glen@acme.com"], "domains": ["acme.com"],
                 "from": "2019", "to": "2021", "archived": false, "confirmed": true, "merged_into": null}],
   "to_confirm": ["email:glen@acme.com"]}"""
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

from pydantic import BaseModel, Field

from kb.schema.models import PartialDate

DEFAULT = "personal"
_DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")
NAMED = "context:"            # an account key naming a context directly
NO_ACCOUNT = "-"              # the word index's account value for a message without one (the default context)


class Context(BaseModel):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")
    name: str
    permanent: bool = False
    accounts: list[str] = []                   # "<channel>:<account>", lower case
    domains: list[str] = []                    # email domains, lower case
    from_: PartialDate | None = Field(None, alias="from")
    to: PartialDate | None = None
    archived: bool = False
    private: bool = False                      # left out unless named: not in "all", not searched (D-055)
    parent: str | None = None                  # a compartment of this wall (D-056; one level only)
    confirmed: bool = True                     # False: made for a new account, the owner has not said yet
    merged_into: str | None = None             # joined into another context; kept so old ids still resolve

    model_config = {"populate_by_name": True}


class Contexts(BaseModel):
    default: str = DEFAULT
    contexts: list[Context] = Field(default_factory=lambda: [Context(id=DEFAULT, name="Personal", permanent=True)])
    to_confirm: list[str] = []                 # accounts placed by the rule below, not yet seen by the owner

    def get(self, cid: str | None) -> Context | None:
        return next((x for x in self.contexts if x.id == cid), None)

    def canonical(self, cid: str | None) -> str:
        """The live context an id stands for (none → the default; joined → the one it joined)."""
        seen = set()
        cid = cid or self.default
        while (x := self.get(cid)) is not None and x.merged_into and cid not in seen:
            seen.add(cid)
            cid = x.merged_into
        return cid if self.get(cid) else self.default

    def live(self) -> list[Context]:
        return [x for x in self.contexts if not x.merged_into]

    def wall(self, cid: str | None) -> str:
        """The wall (top-level context) a context belongs to: itself, or its parent for a compartment (D-056)."""
        cid = self.canonical(cid)
        x = self.get(cid)
        return self.canonical(x.parent) if x and x.parent else cid

    def compartments(self, wall: str) -> list[Context]:
        w = self.canonical(wall)
        return [x for x in self.live() if x.parent and self.canonical(x.parent) == w]

    def of_message(self, account: str | None, context: str | None = None) -> str:
        """The context a stored message is in: the one it was filed under (a rule, the owner), else its account's."""
        if context and self.get(context):
            return self.canonical(context)
        return self.of_source(account)

    def for_account(self, account: str | None) -> str | None:
        """The live context of an account key; "context:<id>" names one directly (a note filed under it)."""
        if not account:
            return None
        a = account.lower()
        if a.startswith(NAMED):
            return self.canonical(a[len(NAMED):]) if self.get(a[len(NAMED):]) else None
        x = next((x for x in self.contexts if a in x.accounts), None)
        return self.canonical(x.id) if x else None

    def of_source(self, account: str | None) -> str:
        """The context a stored message is in now (no account, or one no longer listed → the default)."""
        return self.for_account(account) or self.default

    def account_keys(self, cid: str, with_private: bool = False) -> list[str]:
        """Every account value the word index holds for messages of this context (its own accounts, those of
        contexts joined into it, "context:<id>" for each, and NO_ACCOUNT for the default). A wall includes its
        compartments, the private ones only `with_private` (D-056)."""
        cid = self.canonical(cid)
        targets = {cid} | {x.id for x in self.compartments(cid) if with_private or not x.private}
        ids = [x.id for x in self.contexts if self.canonical(x.id) in targets]
        out = [a for x in self.contexts if x.id in ids for a in x.accounts] + [NAMED + i for i in ids]
        return out + ([NO_ACCOUNT] if cid == self.default else [])

    def for_email(self, email: str | None) -> str | None:
        """The context an email address belongs to by its domain (acme.com, or a subdomain of it)."""
        if not email or "@" not in email:
            return None
        dom = email.rsplit("@", 1)[1].lower().strip(">")
        for x in self.live():
            if any(dom == d or dom.endswith("." + d) for d in x.domains):
                return x.id
        return None

    def archived(self) -> set[str]:
        return {x.id for x in self.live() if x.archived}

    def private(self) -> set[str]:
        return {x.id for x in self.live() if x.private}

    def choosable(self) -> list[Context]:
        """The contexts something new can be filed under: live and not archived."""
        return [x for x in self.live() if not x.archived]

    def label(self, cid: str) -> str:
        x = self.get(self.canonical(cid))
        if x is None:
            return cid
        return f"{self.get(self.canonical(x.parent)).name} › {x.name}" if x.parent and self.get(x.parent) else x.name

    def menu(self) -> str:
        """The contexts to choose from, for a question back to the owner."""
        return ", ".join(f"{x.id} ({self.label(x.id)}{', private' if x.private else ''})" for x in self.choosable()
                         if reaches(self, x.id))                  # only those the caller's key reaches (D-057)


def account_key(channel: str, account: str | None) -> str | None:
    return f"{channel.lower()}:{account.strip().lower()}" if account and account.strip() else None


def entity_context(cx: Contexts, e) -> str:
    return cx.canonical(getattr(e, "context", None))


def item_account(account: str | None, context: str | None) -> str | None:
    """The account key a message is stored with: its account, else "context:<id>" when it was filed under one."""
    if account and account.strip():
        return account.strip().lower()
    return NAMED + context.strip().lower() if context and context.strip() else None


def message_wall(cp, cx: Contexts, source_ids: list[str]) -> str | None:
    """The wall of the message something was learned from (D-056: entries belong to walls)."""
    here = message_context(cp, cx, source_ids)
    return cx.wall(here) if here else None


def message_context(cp, cx: Contexts, source_ids: list[str]) -> str | None:
    """The context of the message something was learned from; None when it has no account (the owner's own typed
    note, an answer, a correction: matched against every context, new entries in the default)."""
    from kb.content import sources as src_mod
    for sid in source_ids[:1]:
        try:
            s = src_mod.load(cp, sid)
        except (KeyError, OSError, ValueError):
            return None
        return cx.of_message(s.account, s.context) if (s.account or s.context) else None
    return None


def stored(cx: Contexts, cid: str | None) -> str | None:
    """The value kept on an entry: its wall (D-056: people and things belong to walls); none for the default
    context (as entries made before contexts)."""
    cid = cx.wall(cid)
    return None if cid == cx.default else cid


def matcher(kp, here: str | None, split=()):
    """Which known entries something from context `here` may be matched to (D-044 item 3): entries of that context
    and the owner's own entry ("me", in every context). here None — the owner's own typed note — may be matched
    to any entry: the owner speaks for every context."""
    if here is None:
        return lambda e: True
    from kb.store import names
    cx = load(kp)
    me = {h.id for h in names.lookup(kp, "me", {"person"}, split)}
    return lambda e: e.id in me or entity_context(cx, e) == here


def _path(kp) -> Path:
    return kp.root / "contexts.json"


def load(kp) -> Contexts:
    from kb.store import files
    p = _path(kp)
    return files.read_json(p, Contexts) if p.exists() else Contexts()


def _save(kp, cx: Contexts, message: str) -> None:
    from kb.store import files, git
    p = _path(kp)
    files.write_json(p, cx.model_dump(mode="json", by_alias=True))
    git.commit(kp.root, message, [p])


def _slug(text: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32] or "context"
    out, n = base, 2
    while out in taken or out == "everywhere":     # the never-store level above the walls (D-059)
        out, n = f"{base}-{n}", n + 1
    return out


OWN_CONTEXT = {"slack"}        # channels whose new accounts are a job of their own (a Slack workspace)


class NeedsContext(ValueError):
    """Something new came in and it is not clear which context it belongs to (D-055): ask the owner."""

    def __init__(self, what: str, menu: str):
        super().__init__(f"which context does this belong to? {what}")
        self.menu = menu


def context_for(kp, key: str | None) -> str:
    """The context for something new from this account key ("email:glen@acme.com"), or for a note (no key).
    Contexts are the owner's (D-055): the memory never makes one. A known account → its context; an email address
    on a domain the owner listed → that context (the account is added to it); with only one context to choose
    from → that one (the account is added to it). Otherwise NeedsContext: the caller sends it back so the owner is
    asked, and it comes again with `context`."""
    from kb.store import files
    cx = load(kp)
    key = key.strip().lower() if key else None
    if key and (cid := cx.for_account(key)) is not None:
        return cid
    if key and key.startswith(NAMED):
        raise ValueError(f"no context called {key[len(NAMED):]!r}")
    choosable = cx.choosable()
    _, _, account = (key or "").partition(":")
    listed = cx.for_email(account) if key and "@" in account else None
    if not listed and len(choosable) != 1:
        raise NeedsContext(f"{key} is not in any context" if key else "it does not say", cx.menu())
    if not key:
        return choosable[0].id
    with files.UserLock(kp.root):
        cx = load(kp)                                      # again, under the lock
        if (cid := cx.for_account(key)) is not None:
            return cid
        target = cx.get(listed) if listed else cx.get(cx.choosable()[0].id)
        target.accounts.append(key)
        _save(kp, cx, f"system: account {key} → {target.id} "
                      f"({'its domain is listed there' if listed else 'the only context'})")
    return target.id


def view(kp, context: str | None):
    """Which contexts a browsing view shows (Home+, D-055): one named context, or every one but the private ones
    ("all" / none). Returns a test on a context id (none = the default)."""
    cx = load(kp)
    check_named(cx, context)                                # the caller's key (D-057 step 4)
    ok = reach(cx)
    if context and context != "all":
        if not cx.get(context.strip().lower()):
            raise ValueError(f"no context called {context!r}")
        want = cx.canonical(context.strip().lower())
        if cx.get(want).parent:                             # a compartment: only what was filed under it
            return lambda cid: cx.canonical(cid) == want
        private = {x.id for x in cx.compartments(want) if x.private}
        return lambda cid: (cx.wall(cid) == want and cx.canonical(cid) not in private
                            and (ok is None or cx.canonical(cid) in ok))
    hidden = cx.private()
    return lambda cid: (cx.canonical(cid) not in hidden and cx.wall(cid) not in hidden
                        and (ok is None or cx.canonical(cid) in ok))


def entities_in(kp, keys: list[str] | None = None, not_keys: list[str] | None = None) -> set[str]:
    """The entries involved in the messages indexed under these account values (or not under these)."""
    from kb.content import store as content_store
    from kb.content.layout import ContentPaths
    words = content_store.text_index(ContentPaths.for_user(kp.root.parent.name))
    hits = words.search(None, accounts=keys, not_accounts=not_keys, limit=max(words.count(), 1))
    return {i for h in hits for i in (h.entity_ids or [])}


def private_only(kp, cx: "Contexts", hidden: set[str], also: set[str] = frozenset()) -> set[str]:
    """Entries known only from hidden private compartments (D-056 item 3, e.g. the lawyer in Divorce): they appear
    in those compartments' messages and in no other message. `also`: other compartments to treat the same (those an
    app's key was not given, D-057 step 4)."""
    private = [x.id for x in cx.live() if x.parent and ((x.private and x.id in hidden) or x.id in also)]
    if not private:
        return set()
    keys = [a for p in private for a in cx.account_keys(p, with_private=True)]
    return entities_in(kp, keys) - entities_in(kp, None, keys)


# ---------------------------------------------------------------- the caller's key (D-057 step 4)
_KEY: ContextVar[frozenset[str] | None] = ContextVar("kb_key_contexts", default=None)


@contextmanager
def key_limit(ids):
    """While inside: the contexts the caller's key was given (an AI app's ticked contexts); None = no limit."""
    t = _KEY.set(None if ids is None else frozenset(ids))
    try:
        yield
    finally:
        _KEY.reset(t)


def key_contexts() -> frozenset[str] | None:
    return _KEY.get()


def reach(cx: Contexts) -> set[str] | None:
    """The live contexts the caller's key reaches, or None when it reaches all of them (no key limit, or every
    context ticked). A context made after the app was connected is not reached until the owner adds it."""
    ids = _KEY.get()
    if ids is None:
        return None
    ok = {cx.canonical(i) for i in ids if cx.get(i)}
    return None if {x.id for x in cx.live()} <= ok else ok


def reaches(cx: Contexts, cid: str | None) -> bool:
    """A context (none = the default) is one the caller's key reaches."""
    ok = reach(cx)
    return ok is None or cx.canonical(cid) in ok


def outside_key(cid) -> "Exception":
    from kb.services.errors import KbError
    return KbError("forbidden", f"this app may not use the context {cid!r} (or there is none)",
                   "the owner chooses an app's contexts when connecting it; use contexts to see yours")


def check_named(cx: Contexts, cid: str | None) -> None:
    """A request naming a context: refused when the key does not reach it. An unknown context is refused the same
    way, so an app cannot learn which contexts exist outside its key."""
    if not cid or _KEY.get() is None or (cid.strip().lower() if isinstance(cid, str) else cid) == "all":
        return
    c = cid.strip().lower()
    if reach(cx) is not None and (not cx.get(c) or not reaches(cx, c)):
        raise outside_key(cid)


def entity_reached(kp, cx: Contexts, eid: str, context: str | None, split=()) -> bool:
    """An entry the caller's key may see: the owner's own entry, or one whose wall the key reaches and that is not
    known only from compartments outside the key (or hidden private ones)."""
    ok = reach(cx)
    if ok is None:
        return True
    from kb.store import names
    if eid in {h.id for h in names.lookup(kp, "me", {"person"}, split)}:
        return True
    if cx.wall(context) not in ok:
        return False
    return eid not in private_only(kp, cx, set(), {x.id for x in cx.live() if x.parent} - ok)


def source_reached(cx: Contexts, account: str | None, context: str | None = None) -> bool:
    """A message the caller's key may see: the context it is in is one the key was given."""
    return reaches(cx, cx.of_message(account, context))



class Scope:
    """What a question or search covers (D-044 item 4): every context unless narrowed to one; archived contexts
    are left out unless asked for (or named)."""

    def __init__(self, kp, context: str | None = None, include_archived: bool = False, split=()):
        from kb.store import names
        cx = self.cx = load(kp)
        check_named(cx, context)                             # the caller's key (D-057 step 4)
        if context and not cx.get(context.strip().lower()):
            raise ValueError(f"no context called {context!r}")
        self.context = cx.canonical(context.strip().lower()) if context else None
        self.hidden = ((set() if include_archived else cx.archived()) | cx.private()) - {self.context}
        if self.context and cx.get(self.context).parent:     # a compartment: its wall is not hidden around it
            self.hidden.discard(cx.wall(self.context))
        self.reach = reach(cx)
        self.by_key = ({x.id for x in cx.live()} - self.reach) if self.reach is not None else set()
        base_hidden = set(self.hidden)
        self.hidden |= self.by_key
        # a compartment the key reaches inside a wall it does not: still searched
        self.through = {k for k in (self.reach or ()) if cx.get(k).parent and k not in self.hidden
                        and cx.wall(k) in self.by_key and cx.wall(k) not in base_hidden}
        self.accounts = cx.account_keys(self.context) if self.context else None
        keep = {a for k in self.through for a in cx.account_keys(k)}
        self.not_accounts = [a for h in sorted(self.hidden) for a in cx.account_keys(h, with_private=True)
                             if not (self.context and a in (self.accounts or [])) and a not in keep] or None
        self.me = {h.id for h in names.lookup(kp, "me", {"person"}, split)} if self.narrows else set()
        self._kp, self._private_only = kp, None

    @property
    def narrows(self) -> bool:
        return self.context is not None or bool(self.hidden)

    def entity_ok(self, e) -> bool:
        if not self.narrows or e.id in self.me:
            return True
        k = self.cx.wall(entity_context(self.cx, e))
        if not ((self.context is None or k == self.cx.wall(self.context)) and k not in self.hidden):
            return False
        if self._private_only is None:
            self._private_only = private_only(self._kp, self.cx, self.hidden,
                                              {k for k in self.by_key if self.cx.get(k).parent})
        return e.id not in self._private_only

    def source_ok(self, account: str | None, context: str | None = None) -> bool:
        """A message (or a meeting, call or schedule learned from one): the context it was filed under, else the
        account it came through. A wall covers its compartments except hidden ones (D-056)."""
        if not self.narrows:
            return True
        k = self.cx.of_message(account, context)
        if k in self.hidden or (self.cx.wall(k) in self.hidden - {self.context} and k not in self.through):
            return False
        if self.context is None:
            return True
        return k == self.context if self.cx.get(self.context).parent else self.cx.wall(k) == self.context

    @property
    def limited(self) -> bool:
        """The caller's key does not reach every context: results are also checked one by one."""
        return self.reach is not None

    def hit_ok(self, h) -> bool:
        """A word-index passage (its stored account value names its context)."""
        return not self.limited or self.source_ok(getattr(h, "account", None) or None)

    def filters(self) -> dict:
        """Word-index filters for the messages in scope."""
        return {"accounts": self.accounts, "not_accounts": self.not_accounts}


# ---------------------------------------------------------------- the owner's changes
def change(kp, cid: str | None = None, *, new: bool = False, name: str | None = None, confirm: bool | None = None,
           archived: bool | None = None, accounts: list[str] = (), domains: list[str] = (), from_=None, to=None,
           join: str | None = None, private: bool | None = None, remove: bool = False,
           parent: str | None = None) -> Context:
    """Add a context (new=True) or change one: its name and dates, confirm it, archive it or bring it back, move
    accounts to it (an account is in one context only), list domains under it, or join it into another (its id
    then stands for that one: messages and entries follow without being rewritten)."""
    from kb.store import files
    with files.UserLock(kp.root):
        cx = load(kp)
        if new:
            cid = cid or _slug(name or "context", {x.id for x in cx.contexts})
            if cx.get(cid):
                raise ValueError(f"there is already a context called {cid!r}")
            x = Context(id=cid, name=name or cid)
            if parent:                                      # a compartment of a wall (D-056: one level only)
                p = cx.get(parent.strip().lower())
                if p is None or p.merged_into:
                    raise ValueError(f"no context called {parent!r}")
                if p.parent:
                    raise ValueError(f"{p.name} is itself a compartment: compartments go one level deep")
                x.parent = p.id
            cx.contexts.append(x)
        else:
            x = cx.get(cid)
            if x is None:
                raise ValueError(f"no context called {cid!r}")
            if x.merged_into:
                raise ValueError(f"{cid!r} was joined into {cx.canonical(cid)!r}: change that one")
        what = ["added" if new else "changed"]
        for d in (from_, to):
            if d is not None and not _DATE.match(d):
                raise ValueError(f"{d!r}: a date is 2019, 2019-03 or 2019-03-15")
        if name is not None:
            x.name = name
        if from_ is not None:
            x.from_ = from_
        if to is not None:
            x.to = to
        if confirm is not None:
            x.confirmed = confirm
            if confirm:                                     # its accounts are where the owner wants them
                cx.to_confirm = [k for k in cx.to_confirm if k not in x.accounts]
        if archived is not None:
            if archived and x.id == cx.default:
                raise ValueError("the default context cannot be archived")
            x.archived, what = archived, [*what, "archived" if archived else "brought back"]
        if private is not None:
            if private and x.id == cx.default:
                raise ValueError("the default context cannot be private")
            x.private, what = private, [*what, "private" if private else "not private"]
        if remove:
            if x.id == cx.default or x.permanent:
                raise ValueError("the default context cannot be removed")
            if cx.compartments(x.id):
                raise ValueError(f"{x.name} has compartments: remove or move them first")
            if x.accounts or any(o.merged_into == x.id for o in cx.contexts) or _has_entries(kp, x.id):
                raise ValueError(f"{x.name} still holds messages or entries: join it into another, or archive it")
            cx.contexts = [o for o in cx.contexts if o.id != x.id]
            _save(kp, cx, f"user: context {x.id} removed")
            return x
        for a in accounts:
            a = a.strip().lower()
            if ":" not in a or a.startswith(NAMED):
                raise ValueError(f"{a!r}: an account is '<channel>:<account>', e.g. email:glen@acme.com")
            for other in cx.contexts:
                other.accounts = [k for k in other.accounts if k != a]
            x.accounts.append(a)
            cx.to_confirm = [k for k in cx.to_confirm if k != a]
        for d in domains:
            d = d.strip().lower().lstrip("@")
            if d in PUBLIC_MAIL:
                raise ValueError(f"{d} is a public mail service: list the addresses as accounts instead")
            for other in cx.contexts:
                other.domains = [k for k in other.domains if k != d]
            x.domains.append(d)
        if join is not None:
            target = cx.canonical(join) if cx.get(join) else None
            if target is None:
                raise ValueError(f"no context called {join!r}")
            if target == x.id or x.id == cx.default:
                raise ValueError("a context cannot be joined into itself, and the default stays")
            x.merged_into, x.confirmed, what = target, True, [*what, f"joined into {target}"]
            cx.to_confirm = [k for k in cx.to_confirm if k not in x.accounts]
            cx.get(target).domains = [*dict.fromkeys([*cx.get(target).domains, *x.domains])]
            x.domains = []
        _save(kp, cx, f"user: context {x.id} {', '.join(what)}")
        return x


def _has_entries(kp, cid: str) -> bool:
    """Whether anything is filed under the context: an entry, or a message filed under it by name."""
    from kb.content import store as content_store
    from kb.content.layout import ContentPaths
    from kb.store import entries
    if any(r.get("context") == cid for r in entries.read(kp).values()):
        return True
    cp = ContentPaths.for_user(kp.root.parent.name)
    return bool(content_store.text_index(cp).search(None, accounts=[NAMED + cid], limit=1))


PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
               "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "fastmail.com", "gmx.com"}
