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

    def account_keys(self, cid: str) -> list[str]:
        """Every account value the word index holds for messages of this context (its own accounts, those of
        contexts joined into it, "context:<id>" for each, and NO_ACCOUNT for the default)."""
        cid = self.canonical(cid)
        ids = [x.id for x in self.contexts if self.canonical(x.id) == cid]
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


def account_key(channel: str, account: str | None) -> str | None:
    return f"{channel.lower()}:{account.strip().lower()}" if account and account.strip() else None


def entity_context(cx: Contexts, e) -> str:
    return cx.canonical(getattr(e, "context", None))


def item_account(account: str | None, context: str | None) -> str | None:
    """The account key a message is stored with: its account, else "context:<id>" when it was filed under one."""
    if account and account.strip():
        return account.strip().lower()
    return NAMED + context.strip().lower() if context and context.strip() else None


def message_context(cp, cx: Contexts, source_ids: list[str]) -> str | None:
    """The context of the message something was learned from; None when it has no account (the owner's own typed
    note, an answer, a correction: matched against every context, new entries in the default)."""
    from kb.content import sources as src_mod
    for sid in source_ids[:1]:
        try:
            acct = src_mod.load(cp, sid).account
        except (KeyError, OSError, ValueError):
            return None
        return cx.of_source(acct) if acct else None
    return None


def stored(cx: Contexts, cid: str | None) -> str | None:
    """The value kept on an entry: none for the default context (as entries made before contexts)."""
    cid = cx.canonical(cid)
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
    while out in taken:
        out, n = f"{base}-{n}", n + 1
    return out


OWN_CONTEXT = {"slack"}        # channels whose new accounts are a job of their own (a Slack workspace)


def context_for(kp, key: str | None) -> str:
    """The context for a message from this account key ("email:glen@acme.com"). No account (a note typed by the
    owner) → the default. A first-seen account is placed by a rule and listed for the owner to confirm once:
      - an email address on a listed domain → that context;
      - an email address on a company domain → a new context of its own (a job), the domain listed under it;
      - a Slack workspace → a new context of its own;
      - anything else (a public mail address, a calendar, an import file, a Zoom account) → the default.
    The owner then confirms, moves the account, or joins the new context into another."""
    from kb.store import files
    if not key:
        return load(kp).default
    key = key.strip().lower()
    cx = load(kp)
    if (cid := cx.for_account(key)) is not None:
        return cid
    if key.startswith(NAMED):
        raise ValueError(f"no context called {key[len(NAMED):]!r}")
    with files.UserLock(kp.root):
        cx = load(kp)                                      # again, under the lock
        if (cid := cx.for_account(key)) is not None:
            return cid
        channel, _, account = key.partition(":")
        dom = account.rsplit("@", 1)[1] if "@" in account else None
        if dom and (cid := cx.for_email(account)):
            target, why = cx.get(cid), f"its domain is listed under {cid}"
        elif (dom and dom not in PUBLIC_MAIL) or (channel in OWN_CONTEXT and account):
            target = Context(id=_slug(dom.split(".")[0] if dom else account.split(".")[0],
                                      {x.id for x in cx.contexts}),
                             name=dom or account, confirmed=False, domains=[dom] if dom else [])
            cx.contexts.append(target)
            why = f"new context {target.id}"
        else:
            target, why = cx.get(cx.default), "the default context"
        target.accounts.append(key)
        cx.to_confirm.append(key)
        _save(kp, cx, f"system: account {key} → {why}")
    return target.id


class Scope:
    """What a question or search covers (D-044 item 4): every context unless narrowed to one; archived contexts
    are left out unless asked for (or named)."""

    def __init__(self, kp, context: str | None = None, include_archived: bool = False, split=()):
        from kb.store import names
        cx = self.cx = load(kp)
        if context and not cx.get(context.strip().lower()):
            raise ValueError(f"no context called {context!r}")
        self.context = cx.canonical(context.strip().lower()) if context else None
        self.hidden = set() if include_archived else cx.archived() - {self.context}
        self.accounts = cx.account_keys(self.context) if self.context else None
        self.not_accounts = [a for h in sorted(self.hidden) for a in cx.account_keys(h)] or None
        self.me = {h.id for h in names.lookup(kp, "me", {"person"}, split)} if self.narrows else set()

    @property
    def narrows(self) -> bool:
        return self.context is not None or bool(self.hidden)

    def entity_ok(self, e) -> bool:
        if not self.narrows or e.id in self.me:
            return True
        k = entity_context(self.cx, e)
        return (self.context is None or k == self.context) and k not in self.hidden

    def source_ok(self, account: str | None) -> bool:
        """A message (or a meeting, call or schedule learned from one) by the account it came through."""
        if not self.narrows:
            return True
        k = self.cx.of_source(account)
        return (self.context is None or k == self.context) and k not in self.hidden

    def filters(self) -> dict:
        """Word-index filters for the messages in scope."""
        return {"accounts": self.accounts, "not_accounts": self.not_accounts}


# ---------------------------------------------------------------- the owner's changes
def change(kp, cid: str | None = None, *, new: bool = False, name: str | None = None, confirm: bool | None = None,
           archived: bool | None = None, accounts: list[str] = (), domains: list[str] = (), from_=None, to=None,
           join: str | None = None) -> Context:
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


PUBLIC_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
               "me.com", "mac.com", "aol.com", "proton.me", "protonmail.com", "fastmail.com", "gmx.com"}
