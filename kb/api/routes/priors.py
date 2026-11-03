"""Schema priors (Phase 14, D-043): the shared common-knowledge rules and which are on for this user."""
from fastapi import APIRouter, Body, Depends

from kb.api.deps import current_user, mcp
from kb.schema import priors
from kb.services.context import ctx

router = APIRouter(prefix="/api", tags=["schema"])


@router.get("/priors", operation_id="priors_get", openapi_extra=mcp(read_only=True),
            summary="The common-knowledge rules used when answering (lives in Boulder → lives in Colorado …)")
def priors_get(user: str = Depends(current_user)):
    """Each rule with its id, what it does, where it comes from (schema.org, Wikidata) and whether it is on. Facts
    they work out are given as 'inferred' in retrieve, never stored."""
    return {"priors": priors.describe(ctx(user).kp)}


@router.post("/priors", operation_id="priors_set", openapi_extra=mcp(read_only=False, idempotent=True),
             summary="Switch a common-knowledge rule on or off for this user")
def priors_set(prior_id: str = Body(..., embed=True, max_length=80, description="an id from priors_get"),
               on: bool = Body(..., embed=True), user: str = Depends(current_user)):
    """Only when the owner asks (e.g. 'don't assume people live where their town is')."""
    return {"priors": priors.set_on(user, prior_id, on)}
