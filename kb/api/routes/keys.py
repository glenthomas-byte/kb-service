"""The Access page (D-057 step 5): the person's connected AI apps and program keys.

- Connected apps: name, contexts, when connected and last used; disconnect; change contexts (from the app's next
  request).
- Program keys (scripts, a future worker): made here with a name, chosen contexts and an expiry; the key is shown
  once and kept only as a fingerprint; revoke.

Only the person themself (signed in on the web, this computer, or a full key in token mode) — never an app's key or
a limited key. Not MCP tools (include_in_schema=False). Invites are the owners' part of the page (routes/access.py).
"""
from typing import Literal

from fastapi import APIRouter, Body, Depends
from pydantic import BaseModel, Field

from kb.api import accounts, oauth, tokens
from kb.api.deps import auth_mode, current_web_user
from kb.services.errors import KbError

router = APIRouter(prefix="/api/access", tags=["access"], include_in_schema=False)

DAYS = (30, 90, 365, 0)                     # a program key's expiry choices (0 = never)


class ContextRow(BaseModel):
    id: str
    label: str
    private: bool = False
    compartment: bool = False


class AppRow(BaseModel):
    id: str
    name: str
    contexts: list[str]
    created_at: str
    last_used: str | None = None


class KeyRow(BaseModel):
    prefix: str
    name: str
    contexts: list[str] | None = None           # None: every context (made with `kb tokens`)
    created_at: str
    expires_at: str | None = None
    last_used: str | None = None


class MineOut(BaseModel):
    apps: list[AppRow] = Field(default_factory=list)
    keys: list[KeyRow] = Field(default_factory=list)
    contexts: list[ContextRow] = Field(default_factory=list)
    can_manage_access: bool = False             # an owner: sees the invites part
    auth: str


class NewKeyOut(BaseModel):
    key: str                                    # shown once
    row: KeyRow


def _contexts(user: str) -> list[ContextRow]:
    from kb.api.routes.oauth import _context_rows
    return [ContextRow(id=i, label=label, private=private, compartment=sub)
            for i, label, private, sub in _context_rows(user)]


def _picked(user: str, picked: list[str]) -> list[str]:
    known = [c.id for c in _contexts(user)]
    out = [c for c in known if c in set(picked)]
    if not out:
        raise KbError("validation", "tick at least one context")
    return out


def _key_row(t: dict) -> KeyRow:
    return KeyRow(prefix=t["prefix"], name=t["label"], contexts=t.get("contexts"), created_at=t["created_at"],
                  expires_at=t.get("expires_at"), last_used=t.get("last_used"))


@router.get("/mine", response_model=MineOut)
def mine(user: str = Depends(current_web_user)):
    mode = auth_mode()
    return MineOut(apps=[AppRow(**g) for g in oauth.grants_for(user)], keys=[_key_row(t) for t in tokens.for_user(user)],
                   contexts=_contexts(user), can_manage_access=mode == "local" or accounts.is_owner(user), auth=mode)


@router.post("/apps/revoke", response_model=MineOut)
def app_revoke(id: str = Body(..., embed=True, max_length=80), user: str = Depends(current_web_user)):
    oauth.revoke_grant(user, id)
    return mine(user)


@router.post("/apps/contexts", response_model=MineOut)
def app_contexts(id: str = Body(..., embed=True, max_length=80),
                 contexts: list[str] = Body(..., embed=True, max_length=100), user: str = Depends(current_web_user)):
    oauth.set_contexts(user, id, _picked(user, contexts))
    return mine(user)


@router.post("/keys/create", response_model=NewKeyOut)
def key_create(name: str = Body(..., embed=True, min_length=1, max_length=80),
               contexts: list[str] = Body(..., embed=True, max_length=100),
               days: Literal[30, 90, 365, 0] = Body(90, embed=True), user: str = Depends(current_web_user)):
    key = tokens.create(user, name.strip(), days=days, contexts=_picked(user, contexts))
    return NewKeyOut(key=key, row=_key_row(tokens.lookup(key)))


@router.post("/keys/revoke", response_model=MineOut)
def key_revoke(prefix: str = Body(..., embed=True, max_length=20), user: str = Depends(current_web_user)):
    tokens.revoke_own(user, prefix)
    return mine(user)
