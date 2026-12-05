"""Access (D-057): invites and accounts — who may sign in. The owner's own, on the web; never MCP tools (left out
of the schema, like /api/admin): an AI app does not decide who gets into the service."""
from fastapi import APIRouter, Body, Depends

from kb.api import accounts
from kb.api.deps import current_owner

router = APIRouter(prefix="/api/access", include_in_schema=False)


@router.get("/accounts", response_model=accounts.AccountsOut)
def access_accounts(_: str = Depends(current_owner)):
    return accounts.list_accounts()


@router.post("/invite", response_model=accounts.AccountOut)
def access_invite(email: str = Body(..., embed=True, max_length=254),
                  user_id: str | None = Body(None, embed=True, max_length=40),
                  role: str = Body("member", embed=True),
                  owner: str = Depends(current_owner)):
    return accounts.invite(owner, email, user_id=user_id, role=role)


@router.post("/withdraw", response_model=accounts.AccountOut)
def access_withdraw(email: str = Body(..., embed=True, max_length=254), owner: str = Depends(current_owner)):
    return accounts.withdraw(owner, email)
