"""Udførelse af handlinger i API v2 (kontraktens afsnit 6)."""

import logging

from fastapi import APIRouter, HTTPException, status

from app.api.dependencies import RunAccessServiceDep
from app.api.v2.deps import ActionServiceDep, CaseServiceDep
from app.api.v2.identity import V2User
from app.core.action_ref import InvalidActionRef, verify_action_ref
from app.integrations.spiff import SpiffError
from app.models.v2 import CloseResponse, ExecuteRequest, RedirectResponse, ViewResponse
from app.services.actions import ActionNotFound, ActionRejected

logger = logging.getLogger(__name__)

router = APIRouter()


@router.post(
    "/execute",
    response_model=ViewResponse | CloseResponse | RedirectResponse,
    summary="Udfør en handling",
    description=(
        "400 ved ugyldig ref, 404 hvis kørslen ikke er synlig, 409 hvis steppet ikke "
        "længere er i en tilstand, hvor handlingen kan udføres, 502 hvis Spiff fejler."
    ),
)
def execute_action(
    body: ExecuteRequest,
    az_ident: V2User,
    access: RunAccessServiceDep,
    actions: ActionServiceDep,
    cases: CaseServiceDep,
) -> ViewResponse | CloseResponse | RedirectResponse:
    try:
        ref = verify_action_ref(body.ref, az_ident)
    except InvalidActionRef as e:
        raise HTTPException(status_code=400, detail="Invalid action ref") from e
    cases.sync_run_case(ref.run_id)
    if not access.can_access(ref.run_id, az_ident):
        raise HTTPException(status_code=404, detail="Process run not found")
    try:
        return actions.execute(ref, body.formData)
    except ActionNotFound as e:
        raise HTTPException(status_code=404, detail="Process run not found") from e
    except ActionRejected as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e)) from e
    except SpiffError as e:
        logger.warning("Spiff call failed: %s", e)
        raise HTTPException(status_code=502, detail="Spiff is unavailable") from e
