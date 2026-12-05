"""Accounts and invites (D-057 step 1): who may sign in. Invite-only: an email address gets in only when it is on
this list, not withdrawn, and (from step 2) Google has confirmed it. Kept in deployment/accounts.json (path:
auth.accounts_file or KB_ACCOUNTS_FILE; git-ignored), keyed by the lower-cased email address.

Roles: `owner` may invite and withdraw; `member` has a memory of their own and nothing more. `operator` (a flag)
also reads /api/admin. The first owner comes from the settings (auth.owner_email, auth.owner_user — by default the
local user), so the owner never has to be invited by anyone. That owner runs the service, so is also an operator.

An account's memory is created at its first sign-in (step 2), not at the invite: withdrawing an invite that was
never used leaves nothing behind. Withdrawing a joined account only stops sign-ins; its memory is kept (erasing is
`kb erase`, D-040)."""
import os
import re
from pathlib import Path

from pydantic import BaseModel

from kb import config, timeutil
from kb.services.errors import KbError, not_found
from kb.store import files

ROLES = ("owner", "member")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


class Account(BaseModel):
    email: str
    user_id: str
    role: str = "member"
    operator: bool = False
    invited_by: str | None = None
    invited_at: str | None = None
    joined_at: str | None = None              # first sign-in (step 2)
    last_sign_in: str | None = None
    withdrawn: bool = False
    withdrawn_at: str | None = None

    @property
    def state(self) -> str:
        return "withdrawn" if self.withdrawn else "joined" if self.joined_at else "invited"


class AccountOut(BaseModel):
    email: str
    user_id: str
    role: str
    operator: bool
    state: str                                # invited | joined | withdrawn
    invited_by: str | None = None
    invited_at: str | None = None
    joined_at: str | None = None
    last_sign_in: str | None = None


class AccountsOut(BaseModel):
    accounts: list[AccountOut]


def path() -> Path:
    p = Path(os.environ.get("KB_ACCOUNTS_FILE")
             or config.get("auth", "accounts_file", default="deployment/accounts.json"))
    return p if p.is_absolute() else config.ROOT / p


def normalise(email: str) -> str:
    e = (email or "").strip().lower()
    if not EMAIL.match(e) or len(e) > 254:
        raise KbError("validation", f"{email!r} is not an email address", "e.g. someone@example.com")
    return e


def _load() -> dict[str, Account]:
    p = path()
    raw = files.read_json(p) if p.exists() else {}
    out = {e: Account.model_validate(a) for e, a in raw.get("accounts", {}).items()}
    owner = config.get("auth", "owner_email")
    if owner:                                 # the settings' owner is always there, and always an owner
        e = normalise(owner)
        user = config.get("auth", "owner_user") or os.environ.get("KB_LOCAL_USER") or config.get("auth", "local_user")
        a = out.get(e) or Account(email=e, user_id=user, invited_by="settings")
        out[e] = a.model_copy(update={"role": "owner", "operator": True, "withdrawn": False, "withdrawn_at": None})
    return out


def _save(data: dict[str, Account]) -> None:
    files.write_json(path(), {"accounts": {e: a.model_dump() for e, a in sorted(data.items())}})
    os.chmod(path(), 0o600)


def _out(a: Account) -> AccountOut:
    return AccountOut(**a.model_dump(include=set(AccountOut.model_fields) - {"state"}), state=a.state)


def list_accounts() -> AccountsOut:
    rows = sorted(_load().values(), key=lambda a: (a.role != "owner", a.withdrawn, a.email))
    return AccountsOut(accounts=[_out(a) for a in rows])


def _user_id_for(email: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", email.split("@")[0]).strip("-_")[:32] or "user"
    if not base[0].isalnum():
        base = "u" + base
    uid, n = base, 2
    while uid in taken:
        uid, n = f"{base}-{n}", n + 1
    return uid


def _taken(data: dict[str, Account]) -> set[str]:
    from kb.jobs.scheduler import users
    return {a.user_id for a in data.values()} | set(users())


def invite(by: str, email: str, user_id: str | None = None, role: str = "member") -> AccountOut:
    """Put an address on the list. `user_id` (the memory's folder name) is made from the address when not given.
    Inviting a withdrawn address again lets it back in, with its old memory."""
    e = normalise(email)
    if role not in ROLES:
        raise KbError("validation", f"unknown role {role!r}", "owner or member")
    with files.UserLock(path().parent):
        data = _load()
        old = data.get(e)
        if old and not old.withdrawn:
            raise KbError("conflict", f"{e} is already {old.state}", "nothing to do")
        if old:                               # withdrawn before: back in, same memory
            if user_id and user_id != old.user_id:
                raise KbError("conflict", f"{e} already has the memory {old.user_id}", "leave user_id out")
            a = old.model_copy(update={"withdrawn": False, "withdrawn_at": None, "role": role, "invited_by": by,
                                       "invited_at": timeutil.iso(timeutil.now_utc())})
        else:
            if user_id:
                if not USER_ID.match(user_id):
                    raise KbError("validation", f"{user_id!r} cannot be a memory name",
                                  "2-40 lower-case letters, digits, - or _")
                if user_id in _taken(data):
                    raise KbError("conflict", f"the memory name {user_id} is taken", "choose another or leave it out")
            a = Account(email=e, user_id=user_id or _user_id_for(e, _taken(data)), role=role, invited_by=by,
                        invited_at=timeutil.iso(timeutil.now_utc()))
        data[e] = a
        _save(data)
    return _out(a)


def withdraw(by: str, email: str) -> AccountOut:
    """Take an address off: it can no longer sign in (its memory, if any, is kept). The settings' owner cannot be
    withdrawn, nor the last owner."""
    e = normalise(email)
    with files.UserLock(path().parent):
        data = _load()
        a = data.get(e)
        if a is None:
            raise not_found(f"account {e}", "see the accounts list")
        if a.withdrawn:
            raise KbError("conflict", f"{e} is already withdrawn", "nothing to do")
        owner = config.get("auth", "owner_email")
        if owner and normalise(owner) == e:
            raise KbError("forbidden", f"{e} is the owner set in the settings", "change auth.owner_email first")
        if a.role == "owner" and sum(x.role == "owner" and not x.withdrawn for x in data.values()) <= 1:
            raise KbError("forbidden", "this is the last owner", "make someone else an owner first")
        a = data[e] = a.model_copy(update={"withdrawn": True, "withdrawn_at": timeutil.iso(timeutil.now_utc())})
        _save(data)
    return _out(a)


def for_email(email: str) -> Account | None:
    """The account allowed to sign in with this address, or None (not invited, or withdrawn). Used by sign-in."""
    try:
        a = _load().get(normalise(email))
    except KbError:
        return None
    return None if a is None or a.withdrawn else a


def for_user(user_id: str) -> Account | None:
    return next((a for a in _load().values() if a.user_id == user_id and not a.withdrawn), None)


def is_owner(user_id: str) -> bool:
    a = for_user(user_id)
    return bool(a and a.role == "owner")


def signed_in(email: str) -> Account:
    """Note a sign-in (D-057 step 2): the first one is when the account joins, and its memory is made if it has
    none yet. Refused when the address is not invited or was withdrawn."""
    from kb.jobs.scheduler import users
    e = normalise(email)
    now = timeutil.iso(timeutil.now_utc())
    with files.UserLock(path().parent):
        data = _load()
        a = data.get(e)
        if a is None or a.withdrawn:
            raise KbError("forbidden", f"{e} is not invited to this memory", "ask the owner for an invite")
        a = data[e] = a.model_copy(update={"joined_at": a.joined_at or now, "last_sign_in": now})
        _save(data)
    if a.user_id not in users():
        from kb.services.context import embedder
        from kb.store.users import init_user
        init_user(a.user_id, embedder=embedder())
    return a
