"""The operator's view (plan 13.3, D-038 item 6): every user's health — counts, AI tasks waiting and the oldest's
age, backlog age, errors in the last day, job failures, disk use, last activity — and no memory content. Not MCP
tools (left out of the schema): an operator watches the service, an AI client does not."""
from fastapi import APIRouter, Depends

from kb import metrics
from kb.api.deps import current_operator
from kb.jobs.scheduler import users
from kb.services.errors import not_found

router = APIRouter(prefix="/api/admin", include_in_schema=False)


@router.get("/users")
def admin_users(_: str = Depends(current_operator)):
    rows = []
    for u in users():
        try:
            rows.append(metrics.user_snapshot(u))
        except Exception as e:                      # a broken store shows as such, never hides the others
            rows.append({"user": u, "error": f"{type(e).__name__}"})
    return {"users": rows, "disk_used_fraction": round(metrics.disk_used_fraction(), 4)}


@router.get("/users/{user_id}")
def admin_user(user_id: str, _: str = Depends(current_operator)):
    if user_id not in users():
        raise not_found(f"user {user_id}", "see /api/admin/users")
    return metrics.user_snapshot(user_id)
