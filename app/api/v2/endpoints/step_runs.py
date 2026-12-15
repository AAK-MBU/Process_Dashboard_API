"""Genstart af et step i API v2."""

from fastapi import APIRouter, HTTPException

from app.api.dependencies import RunAccessServiceDep
from app.api.v2.deps import CaseServiceDep
from app.api.v2.identity import V2User
from app.db.database import SessionDep
from app.models import ProcessStepRun
from app.services.rerun_service import StepRerunError, rerun_step_run

router = APIRouter()


@router.post(
    "/{step_run_id}/rerun",
    summary="Genstart et fejlet step",
    description="Som v1's rerun. 404, hvis brugeren ikke kan se kørslen.",
)
async def rerun_step(
    step_run_id: int,
    session: SessionDep,
    az_ident: V2User,
    access: RunAccessServiceDep,
    cases: CaseServiceDep,
) -> dict:
    step_run = session.get(ProcessStepRun, step_run_id)
    if step_run is not None and step_run.run_id is not None:
        cases.sync_run_case(step_run.run_id)
    if (
        not step_run
        or step_run.deleted_at is not None
        or step_run.run_id is None
        or not access.can_access(step_run.run_id, az_ident)
    ):
        raise HTTPException(status_code=404, detail="Process step run not found")
    try:
        return await rerun_step_run(session, step_run_id)
    except StepRerunError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail) from e
