"""The web start page (D-047): the users this computer can show, and every question asked with how it was searched.
Not MCP tools (left out of the schema): they are for the owner troubleshooting, not for an AI client."""
import os

from fastapi import APIRouter, Depends, Query

from kb import config
from kb.api.deps import current_user
from kb.services import requests

router = APIRouter(prefix="/api", include_in_schema=False)


@router.get("/users", response_model=requests.UsersOut)
def users(user: str = Depends(current_user)):
    from kb.jobs.scheduler import users as all_users
    local = (os.environ.get("KB_AUTH_MODE") or config.get("auth", "mode", default="local")) == "local"
    return requests.UsersOut(users=all_users() if local else [user], current=user, can_switch=local)


@router.get("/requests", response_model=requests.RequestsOut)
def list_requests(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  user: str = Depends(current_user)):
    return requests.list_requests(user, limit, offset)


@router.get("/requests/{material_id}", response_model=requests.RequestOut)
def get_request(material_id: str, user: str = Depends(current_user)):
    return requests.get_request(user, material_id)
