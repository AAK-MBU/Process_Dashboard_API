"""Kørsler i API v2: alt filtreres på den kaldende brugers adgang.

Brugerkald kræver ``X-AZ-Ident``. En kørsel er synlig, når brugeren har adgang til
kørslens SBSYS-sag eller er aktiv deltager på kørslen (se ``RunAccessService``).
Kobling til sag og deltagere vedligeholdes med en admin-nøgle.
"""

from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi_pagination import Page, Params
from fastapi_pagination.ext.sqlmodel import paginate
from sqlalchemy.orm import selectinload

from app.api.dependencies import (
    AzIdentDep,
    RequireAdminKey,
    RequireApiKey,
    RunAccessServiceDep,
    RunServiceDep,
)
from app.api.v1.endpoints.runs import RunFilters, _to_list_items
from app.core.pagination import add_pagination_links
from app.db.database import SessionDep
from app.models import (
    ParticipantCreate,
    ParticipantPublic,
    ProcessRun,
    ProcessRunCreate,
    ProcessRunCreateV2,
    ProcessRunDetailV2,
    ProcessRunListItemV2,
    ProcessStepRun,
    RunCasePublic,
    RunCaseSet,
)

router = APIRouter()


@router.get(
    "/overview",
    response_model=Page[ProcessRunListItemV2],
    summary="Kørsler, brugeren kan se, som tabelrækker",
    description=(
        "Samme filtre, sortering og sidevisning som GET /api/v1/runs/overview, men kun "
        "kørsler, hvor X-AZ-Ident har adgang til sagen i SBSYS-adgangstabellen eller er "
        "aktiv deltager. Hver række har kørslens SBSYS-sag og brugerens adgangsveje."
    ),
)
def list_accessible_runs_overview(
    request: Request,
    response: Response,
    session: SessionDep,
    run_service: RunServiceDep,
    access: RunAccessServiceDep,
    api_key: RequireApiKey,
    az_ident: AzIdentDep,
    filters: RunFilters = Depends(),
    params: Params = Depends(),
) -> Page[ProcessRunListItemV2]:
    """List synlige kørsler med en fast mængde forespørgsler pr. side."""
    statement = access.filter_statement(filters.statement(run_service, api_key), az_ident)
    statement = statement.options(
        selectinload(ProcessRun.steps).selectinload(ProcessStepRun.step),
        selectinload(ProcessRun.process),
    )

    def transform(runs: Sequence[ProcessRun]) -> list[ProcessRunListItemV2]:
        run_ids = [run.id for run in runs]
        cases = access.case_ids(run_ids)
        info = access.access_info(az_ident, run_ids)
        return [
            ProcessRunListItemV2(
                **item.model_dump(),
                sbsys_case_id=cases.get(item.id),
                access=info[item.id],
            )
            for item in _to_list_items(runs)
        ]

    page_data = paginate(session, statement, params, transformer=transform)
    add_pagination_links(request, response, page_data)
    return page_data


@router.post(
    "/",
    response_model=ProcessRunDetailV2,
    status_code=status.HTTP_201_CREATED,
    summary="Opret en kørsel, eventuelt knyttet til en SBSYS-sag",
)
def create_run(
    body: ProcessRunCreateV2,
    run_service: RunServiceDep,
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
) -> ProcessRunDetailV2:
    """Opret kørslen med steps, og knyt den til sagen, hvis sbsys_case_id er givet."""
    run = run_service.create_run_with_steps(
        ProcessRunCreate.model_validate(body.model_dump(exclude={"sbsys_case_id"}))
    )
    case_id = None
    if body.sbsys_case_id:
        try:
            case_id = access.set_case(run.id, body.sbsys_case_id).sbsys_case_id
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    detail = ProcessRunDetailV2.model_validate(run, from_attributes=True)
    detail.sbsys_case_id = case_id
    return detail


@router.get(
    "/{run_id}",
    response_model=ProcessRunDetailV2,
    summary="En kørsel, brugeren kan se",
    description="404, hvis kørslen ikke findes, eller X-AZ-Ident ikke har adgang til den.",
)
def get_accessible_run(
    run_id: int,
    session: SessionDep,
    access: RunAccessServiceDep,
    az_ident: AzIdentDep,
) -> ProcessRunDetailV2:
    """Hent kørslen med steps, sag og adgangsveje."""
    if not access.can_access(run_id, az_ident):
        raise HTTPException(status_code=404, detail="Process run not found")
    run = session.get(ProcessRun, run_id)
    detail = ProcessRunDetailV2.model_validate(run, from_attributes=True)
    detail.sbsys_case_id = access.case_ids([run_id]).get(run_id)
    detail.access = access.access_info(az_ident, [run_id])[run_id]
    return detail


@router.get(
    "/{run_id}/case",
    response_model=RunCasePublic,
    summary="Kørslens SBSYS-sag",
)
def get_run_case(
    run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> RunCasePublic:
    """Hent kørslens sagskobling (404, hvis den ikke er knyttet til en sag)."""
    link = access.get_case(run_id)
    return RunCasePublic(run_id=link.run_id, sbsys_case_id=link.sbsys_case_id)


@router.put(
    "/{run_id}/case",
    response_model=RunCasePublic,
    summary="Knyt kørslen til en SBSYS-sag",
)
def set_run_case(
    run_id: int, body: RunCaseSet, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> RunCasePublic:
    """Opret eller erstat kørslens sagskobling."""
    try:
        link = access.set_case(run_id, body.sbsys_case_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return RunCasePublic(run_id=link.run_id, sbsys_case_id=link.sbsys_case_id)


@router.delete(
    "/{run_id}/case",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Fjern kørslens SBSYS-sag",
)
def clear_run_case(run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey) -> None:
    """Slet kørslens sagskobling."""
    access.clear_case(run_id)


@router.get(
    "/{run_id}/participants",
    response_model=list[ParticipantPublic],
    summary="Deltagere på kørslen",
)
def list_participants(
    run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> list[ParticipantPublic]:
    """List alle deltagerrækker på kørslen, også udløbne."""
    return [
        ParticipantPublic.model_validate(row, from_attributes=True)
        for row in access.list_participants(run_id)
    ]


@router.post(
    "/{run_id}/participants",
    response_model=ParticipantPublic,
    status_code=status.HTTP_201_CREATED,
    summary="Tilknyt en person til kørslen eller et step",
)
def add_participant(
    run_id: int,
    body: ParticipantCreate,
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
) -> ParticipantPublic:
    """Opret en deltagerrække. step_id skal tilhøre kørslens proces."""
    try:
        row = access.add_participant(run_id, body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return ParticipantPublic.model_validate(row, from_attributes=True)


@router.delete(
    "/{run_id}/participants/{participant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Fjern en deltager fra kørslen",
)
def remove_participant(
    run_id: int,
    participant_id: int,
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
) -> None:
    """Slet en deltagerrække."""
    access.remove_participant(run_id, participant_id)
