"""Kørsler i API v2. Alt filtreres på den kaldende brugers adgang (kontraktens afsnit 2–4).

Brugerkald kræver en BFF-nøgle og ``X-User-Assertion`` (se ``app.api.v2.identity``).
Kobling til sag og deltagere vedligeholdes med en admin-nøgle.
"""

from collections.abc import Sequence

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi_pagination import Page, Params
from fastapi_pagination.ext.sqlmodel import paginate

from app.api.dependencies import RequireAdminKey, RunAccessServiceDep
from app.api.v2.deps import ActionServiceDep, CaseServiceDep, RunFiltersDep, V2RunServiceDep
from app.api.v2.identity import V2User
from app.core.pagination import add_pagination_links
from app.db.database import SessionDep
from app.models import ParticipantCreate, ParticipantPublic, ProcessRun, RunCasePublic, RunCaseSet
from app.models.v2 import CountsRequest, FacetValue, RunRow, RunWithSteps

router = APIRouter()


def _bad_request(e: ValueError) -> HTTPException:
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


@router.get("/", response_model=Page[RunWithSteps], summary="Synlige kørsler med steps")
def list_runs(
    request: Request,
    response: Response,
    session: SessionDep,
    az_ident: V2User,
    service: V2RunServiceDep,
    actions: ActionServiceDep,
    filters: RunFiltersDep,
    params: Params = Depends(),
) -> Page[RunWithSteps]:
    """Kørsler med steps, ikon og handlinger pr. step."""
    try:
        statement = service.with_loading(service.statement(filters, az_ident))
    except ValueError as e:
        raise _bad_request(e) from e

    def transform(runs: Sequence[ProcessRun]) -> list[RunWithSteps]:
        return service.to_runs_with_steps(runs, az_ident, actions)

    page = paginate(session, statement, params, transformer=transform)
    add_pagination_links(request, response, page)
    return page


@router.get("/overview", response_model=Page[RunRow], summary="Synlige kørsler som tabelrækker")
def list_runs_overview(
    request: Request,
    response: Response,
    session: SessionDep,
    az_ident: V2User,
    service: V2RunServiceDep,
    filters: RunFiltersDep,
    params: Params = Depends(),
) -> Page[RunRow]:
    """Rækker med stepoptælling, aktuelt step og adgangsveje."""
    try:
        statement = service.with_loading(service.statement(filters, az_ident))
    except ValueError as e:
        raise _bad_request(e) from e
    page = paginate(
        session, statement, params, transformer=lambda runs: service.to_rows(runs, az_ident)
    )
    add_pagination_links(request, response, page)
    return page


@router.post("/counts", response_model=dict[str, int], summary="Antal synlige kørsler pr. spand")
def count_runs(body: CountsRequest, az_ident: V2User, service: V2RunServiceDep) -> dict[str, int]:
    """Hver spand er de fælles filtre AND spandens egne filtre."""
    try:
        return service.counts(body, az_ident)
    except ValueError as e:
        raise _bad_request(e) from e


@router.get("/facets", response_model=list[FacetValue], summary="Værdier og antal for et felt")
def run_facets(
    az_ident: V2User,
    service: V2RunServiceDep,
    filters: RunFiltersDep,
    field: str = Query(..., description="process_id eller meta.<felt>"),
) -> list[FacetValue]:
    try:
        return service.facets(field, filters, az_ident)
    except ValueError as e:
        raise _bad_request(e) from e


@router.get("/{run_id}", response_model=RunWithSteps, summary="En synlig kørsel med steps")
def get_run(
    run_id: int,
    az_ident: V2User,
    service: V2RunServiceDep,
    actions: ActionServiceDep,
    cases: CaseServiceDep,
) -> RunWithSteps:
    """404, hvis kørslen ikke findes, eller brugeren ikke kan se den. Principalerne for
    kørslens sag hentes igen i sagssystemet først."""
    cases.sync_run_case(run_id)
    run = service.get_visible_run(run_id, az_ident)
    if run is None:
        raise HTTPException(status_code=404, detail="Process run not found")
    return service.to_runs_with_steps([run], az_ident, actions)[0]


# --- Admin: sagskobling og deltagere ------------------------------------------------


@router.get("/{run_id}/case", response_model=RunCasePublic, summary="[Admin] Kørslens sag")
def get_run_case(
    run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> RunCasePublic:
    system, case_id = access.get_case(run_id)
    return RunCasePublic(run_id=run_id, case_system=system, case_id=case_id)


@router.put(
    "/{run_id}/case", response_model=RunCasePublic, summary="[Admin] Knyt kørslen til en sag"
)
def set_run_case(
    run_id: int, body: RunCaseSet, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> RunCasePublic:
    try:
        system, case_id = access.set_case(run_id, body.case_system, body.case_id)
    except ValueError as e:
        raise _bad_request(e) from e
    return RunCasePublic(run_id=run_id, case_system=system, case_id=case_id)


@router.delete(
    "/{run_id}/case", status_code=status.HTTP_204_NO_CONTENT, summary="[Admin] Fjern kørslens sag"
)
def clear_run_case(run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey) -> None:
    access.clear_case(run_id)


@router.get(
    "/{run_id}/participants",
    response_model=list[ParticipantPublic],
    summary="[Admin] Deltagere på kørslen",
)
def list_participants(
    run_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> list[ParticipantPublic]:
    return [
        ParticipantPublic.model_validate(row, from_attributes=True)
        for row in access.list_participants(run_id)
    ]


@router.post(
    "/{run_id}/participants",
    response_model=ParticipantPublic,
    status_code=status.HTTP_201_CREATED,
    summary="[Admin] Tilknyt en person til kørslen eller et step",
)
def add_participant(
    run_id: int, body: ParticipantCreate, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> ParticipantPublic:
    try:
        row = access.add_participant(run_id, body)
    except ValueError as e:
        raise _bad_request(e) from e
    return ParticipantPublic.model_validate(row, from_attributes=True)


@router.delete(
    "/{run_id}/participants/{participant_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Admin] Fjern en deltager fra kørslen",
)
def remove_participant(
    run_id: int, participant_id: int, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> None:
    access.remove_participant(run_id, participant_id)
