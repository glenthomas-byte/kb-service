"""Never-store rules (D-059). Thin: each calls one service function.

- `suggest_never_store` is the one AI tool: an app suggests a rule, which waits in the owner's review list.
- Everything else (the rules, accepting or rejecting a suggestion) is the owner's, on the web: not MCP tools
  (include_in_schema=False), and refused to AI apps — over MCP, or with an app's or a limited key.
"""
from typing import Any

from fastapi import APIRouter, Body, Depends, Request

from kb.api.deps import current_user, current_web_user, mcp
from kb.services import never_store as svc
from kb.services.errors import KbError

router = APIRouter(prefix="/api/never-store", tags=["never-store"])
web = APIRouter(prefix="/api/never-store", tags=["never-store"], include_in_schema=False)

WHEN = ("conditions, each a list where any value counts (all the conditions given must hold): from, to (an address, "
        "a name or a domain like @acme.com), label (a Gmail label), channel (#hr-private), subject, text (words or "
        "phrases, matched whole, ignoring capitals)")


def owner_on_the_web(request: Request) -> str:
    """The owner themself (signed in on the web, or this computer in local mode) — never an AI app."""
    if request.headers.get("x-kb-channel") == "mcp":
        raise KbError("forbidden", "never-store rules are the owner's: an AI app can only suggest one",
                      "use suggest_never_store; the owner decides it on the web")
    return current_web_user(request)


def _app_name(request: Request) -> str:
    gid = getattr(request.state, "kb_app", None)
    if gid:
        from kb.api import oauth
        g = next((x for x in oauth.grants_for(getattr(request.state, "kb_user", "") or "") if x["id"] == gid), None)
        if g:
            return g["name"]
    return "an AI app" if request.headers.get("x-kb-channel") == "mcp" else "the web"


@router.post("/suggest", operation_id="suggest_never_store", response_model=svc.SuggestOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Suggest a never-store rule to the owner: messages matching it would be dropped before saving")
def suggest(request: Request,
            name: str = Body(..., embed=True, min_length=1, max_length=80, description="a short name, e.g. 'HR'"),
            level: str = Body(..., embed=True, max_length=40, description=(
                "where it applies: 'everywhere', a context, or a compartment (ids from contexts). Required and never "
                "guessed: if the owner did not say where, ask them first.")),
            when: dict[str, Any] = Body(..., embed=True, description=WHEN),
            reason: str | None = Body(None, embed=True, max_length=500, description="why, in the owner's words"),
            user: str = Depends(current_user)):
    """Nothing changes until the owner accepts it in their review list on the web (they may change its level or
    conditions). Suggest a rule only when the owner asked for one. Suggesting the same rule again returns the
    waiting one."""
    return svc.suggest(user, name, level, when, reason, suggested_by=_app_name(request))


# ---------------------------------------------------------------- the owner's, on the web
@web.get("", response_model=svc.RulesOut)
def rules(user: str = Depends(owner_on_the_web)):
    return svc.list_rules(user)


@web.post("", response_model=svc.RulesOut)
def add(name: str = Body(..., embed=True, min_length=1, max_length=80), level: str | None = Body(None, embed=True),
        when: dict[str, Any] = Body(..., embed=True), starter: str | None = Body(None, embed=True, max_length=40),
        user: str = Depends(owner_on_the_web)):
    return svc.add_rule(user, name, level, when, starter=starter)


@web.post("/try", response_model=svc.TryOut)
def try_it(level: str | None = Body(None, embed=True), when: dict[str, Any] = Body(..., embed=True),
           user: str = Depends(owner_on_the_web)):
    """How many stored messages the rule would have caught (reads only)."""
    return svc.try_rule(user, level, when)


@web.post("/{rule_id}", response_model=svc.RulesOut)
def change(rule_id: str, name: str | None = Body(None, embed=True, max_length=80),
           level: str | None = Body(None, embed=True), when: dict[str, Any] | None = Body(None, embed=True),
           user: str = Depends(owner_on_the_web)):
    return svc.change_rule(user, rule_id, name, level, when)


@web.post("/{rule_id}/remove", response_model=svc.RulesOut)
def remove(rule_id: str, user: str = Depends(owner_on_the_web)):
    return svc.remove_rule(user, rule_id)


@web.post("/suggestions/{proposal_id}/accept", response_model=svc.RulesOut)
def accept(proposal_id: str, name: str | None = Body(None, embed=True, max_length=80),
           level: str | None = Body(None, embed=True), when: dict[str, Any] | None = Body(None, embed=True),
           user: str = Depends(owner_on_the_web)):
    return svc.accept(user, proposal_id, name, level, when)


@web.post("/suggestions/{proposal_id}/reject")
def reject(proposal_id: str, reason: str | None = Body(None, embed=True, max_length=500),
           user: str = Depends(owner_on_the_web)):
    svc.reject(user, proposal_id, reason)
    return {"proposal_id": proposal_id, "status": "rejected"}
