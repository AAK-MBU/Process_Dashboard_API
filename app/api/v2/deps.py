"""Fælles dependencies for API v2."""

from typing import Annotated

from fastapi import Depends, Query
from sqlmodel import Session

from app.db.database import get_session
from app.integrations.spiff import SpiffClient, get_spiff_client
from app.models.v2 import RunFilterParams
from app.services.actions import ActionService
from app.services.case_service import CaseService
from app.services.v2_runs import V2RunService


def get_v2_run_service(db: Session = Depends(get_session)) -> V2RunService:
    return V2RunService(db)


def get_case_service(db: Session = Depends(get_session)) -> CaseService:
    return CaseService(db)


def get_action_service(
    db: Session = Depends(get_session), spiff: SpiffClient = Depends(get_spiff_client)
) -> ActionService:
    return ActionService(db, spiff)


def run_filter_params(
    process_id: str | None = Query(None, description="Ét id eller en kommaliste, fx 1,2"),
    run_status: str | None = Query(
        None, description="Kommaliste: pending, running, completed, failed, cancelled"
    ),
    step_status: str | None = Query(
        None,
        description=(
            "Kommaliste. Kørsler med mindst ét step i en af statusserne: pending, running, "
            "action_required, completed, failed, skipped, cancelled"
        ),
    ),
    q: str | None = Query(None, description="Fritekst i entity_id, entity_name og metadata"),
    failed_at: int | None = Query(None, description="Kørsler, der fejlede på dette step_id"),
    meta_filter: list[str] | None = Query(
        None, description="felt:værdi. Kan gentages (samme felt OR, forskellige felter AND)"
    ),
    case_system: str | None = Query(None, description="Sagssystem (exact match)"),
    case_id: str | None = Query(None, description="Sagens nøgle (exact match)"),
    created_after: str | None = Query(None),
    created_before: str | None = Query(None),
    started_after: str | None = Query(None),
    started_before: str | None = Query(None),
    finished_after: str | None = Query(None),
    finished_before: str | None = Query(None),
    overdue: bool | None = Query(
        None, description="true: et ventende step har overskredet sin tidsfrist. false: ingen har"
    ),
    my_tasks: bool | None = Query(
        None, description="true: et ventende step er tildelt en af brugerens principaler"
    ),
    order_by: str = Query(
        "created_at",
        description=(
            "Kolonne på kørslen, meta.<felt>, process_name, duration, deadline (sidste "
            "tidsfrist) eller step:<step_id>.status|started_at|finished_at"
        ),
    ),
    sort_direction: str = Query("desc", pattern="^(asc|desc)$"),
) -> RunFilterParams:
    """Kontraktens fælles filtre som query-parametre."""
    return RunFilterParams(**{k: v for k, v in locals().items()})


V2RunServiceDep = Annotated[V2RunService, Depends(get_v2_run_service)]
CaseServiceDep = Annotated[CaseService, Depends(get_case_service)]
ActionServiceDep = Annotated[ActionService, Depends(get_action_service)]
RunFiltersDep = Annotated[RunFilterParams, Depends(run_filter_params)]
