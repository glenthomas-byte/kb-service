"""Contexts (D-044): personal and each job kept apart. Thin: each calls one service function."""
from fastapi import APIRouter, Body, Depends

from kb.api.deps import current_user, mcp
from kb.services import contexts

router = APIRouter(prefix="/api", tags=["contexts"])


@router.get("/contexts", operation_id="contexts", response_model=contexts.ContextsOut, response_model_by_alias=True,
            openapi_extra=mcp(read_only=True),
            summary="The parts of the owner's life kept apart (personal, each job): accounts, domains, dates")
def list_contexts(user: str = Depends(current_user)):
    """A message's context comes from the account it came through (an email address, a calendar, a Slack
    workspace, an import file). to_confirm lists contexts made for a new account: ask the owner once."""
    return contexts.list_contexts(user)


@router.post("/contexts", operation_id="context_change", response_model=contexts.ContextsOut,
             response_model_by_alias=True, openapi_extra=mcp(read_only=False, idempotent=False),
             summary="Add or change a context, on the owner's word: name and dates, private, join into another, "
                     "accounts, domains, archive, remove")
def context_change(context: str | None = Body(None, embed=True, max_length=40, description="its id (from contexts)"),
                   new: bool = Body(False, embed=True, description="add a context (id optional, from the name)"),
                   name: str | None = Body(None, embed=True, max_length=200, description="e.g. Acme"),
                   confirm: bool | None = Body(None, embed=True, description="the owner said it is right"),
                   join: str | None = Body(None, embed=True, max_length=40,
                                           description="it is part of this other context (e.g. a second Acme "
                                                       "address): its messages and entries count as that one's"),
                   accounts: list[str] = Body([], embed=True, max_length=50,
                                              description="move these accounts to it, e.g. email:glen@acme.com"),
                   domains: list[str] = Body([], embed=True, max_length=50,
                                             description="email domains of it, e.g. acme.com (contacts, new accounts)"),
                   from_: str | None = Body(None, embed=True, alias="from", pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$",
                                            description="when it began, e.g. 2019 or 2019-03"),
                   to: str | None = Body(None, embed=True, pattern=r"^\d{4}(-\d{2}(-\d{2})?)?$",
                                         description="when it ended"),
                   archived: bool | None = Body(None, embed=True,
                                                description="true: left out of normal questions (a past job)"),
                   private: bool | None = Body(None, embed=True, description="true: left out unless named (D-055)"),
                   remove: bool = Body(False, embed=True, description="remove it (only when it holds nothing)"),
                   parent: str | None = Body(None, embed=True, max_length=40,
                                             description="with new: make it a compartment of this context (D-056)"),
                   user: str = Depends(current_user)):
    """Only on the owner's word. Joining keeps the old id pointing to the other context, so nothing is rewritten.
    Moving an account moves its messages, and the entries seen only in them (others stay: link with
    same_person)."""
    return contexts.change_context(user, context, new=new, name=name, confirm=confirm, archived=archived,
                                   accounts=accounts, domains=domains, from_=from_, to=to, join=join,
                                   private=private, remove=remove, parent=parent)


@router.post("/entities/same_person", operation_id="same_person", response_model=contexts.SamePersonOut,
             openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Two entries in different contexts are the same person: link them (never merged)")
def same_person(a_id: str = Body(..., embed=True), b_id: str = Body(..., embed=True),
                reason: str | None = Body(None, embed=True, max_length=300), user: str = Depends(current_user)):
    """E.g. a friend who also worked with the owner at Acme. Each entry keeps its own facts; questions about one
    also bring the other's meetings and calls. Within one context use merge instead."""
    return contexts.same_person(user, a_id, b_id, reason)
