"""Sager i API v2: sagslisten, sagssiden og start af workflows (kontraktens afsnit 4–5)."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from fastapi_pagination import Page, Params
from fastapi_pagination.ext.sqlalchemy import paginate

from app.api.v2.deps import ActionServiceDep, CaseServiceDep, V2RunServiceDep
from app.api.v2.identity import V2User
from app.core.pagination import add_pagination_links
from app.db.database import SessionDep
from app.integrations.case_system import CaseSystemError, DocumentsUnavailable
from app.integrations.spiff import SpiffError
from app.models.v2 import (
    CaseDocumentPublic,
    CaseDocuments,
    CasePage,
    CaseV2,
    RunWithSteps,
    StartFormResponse,
    StartRunRequest,
)
from app.services.case_service import CaseAccessDenied, StartFormInvalid, UnknownWorkflow

logger = logging.getLogger(__name__)

router = APIRouter()

_NOT_FOUND = HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Case not found")


@router.get("", response_model=Page[CaseV2], summary="Sager, brugeren har adgang til")
def list_cases(
    request: Request,
    response: Response,
    session: SessionDep,
    az_ident: V2User,
    cases: CaseServiceDep,
    q: str | None = Query(None, description="Fritekst i sagsnummer, sags-id og enhed"),
    enhed: str | None = Query(None, description="Kun sager i denne enhed (exact match)"),
    run_status: str | None = Query(
        None, description="Kommaliste. Sager med mindst én synlig kørsel i en af statusserne"
    ),
    params: Params = Depends(),
) -> Page[CaseV2]:
    """Også sager uden kørsler. Nyeste aktivitet først."""
    try:
        statement = cases.list_statement(az_ident, q=q, enhed=enhed, run_status=run_status)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    page = paginate(session, statement, params, transformer=cases.rows_to_cases)
    add_pagination_links(request, response, page)
    return page


@router.put(
    "/{case_system}/{case_ref}",
    response_model=CasePage,
    summary="Åbn sagssiden (opretter sagen første gang)",
    description=(
        "Idempotent. Oversætter case_ref til sagens id, henter adgang fra sagssystemet for "
        "ukendte sager og opretter sagen. 404 uden adgang, 502 hvis sagssystemet fejler."
    ),
)
def open_case(
    case_system: str,
    case_ref: str,
    az_ident: V2User,
    cases: CaseServiceDep,
    runs: V2RunServiceDep,
) -> CasePage:
    try:
        case = cases.open_case(case_system, case_ref, az_ident)
    except CaseAccessDenied as e:
        raise _NOT_FOUND from e
    except CaseSystemError as e:
        raise HTTPException(status_code=502, detail="Case system is unavailable") from e
    visible = runs.visible_runs_for_case(case.case_system, case.case_id, az_ident)
    return CasePage(
        case=cases.get_case_v2(case, az_ident),
        runs=runs.to_rows(visible, az_ident),
        workflows=cases.workflows(case.case_system, case.case_id, az_ident),
    )


@router.get(
    "/{case_system}/{case_id}/workflows/{workflow}/start-form",
    response_model=StartFormResponse,
    summary="Startformularen for en workflowtype på sagen",
    description=(
        "Skemaet fra workflowets message start event i Spiff. schema er null, hvis "
        "workflowtypen ikke har en startformular. 404 uden adgang til sagen, 400 ved ukendt "
        "workflowtype, 502 hvis Spiff fejler."
    ),
)
def get_start_form(
    case_system: str,
    case_id: str,
    workflow: str,
    az_ident: V2User,
    cases: CaseServiceDep,
    actions: ActionServiceDep,
) -> StartFormResponse:
    try:
        form = cases.start_form(case_system, case_id, workflow, az_ident, actions.spiff)
    except CaseAccessDenied as e:
        raise _NOT_FOUND from e
    except UnknownWorkflow as e:
        raise HTTPException(status_code=400, detail=f"Unknown workflow '{workflow}'") from e
    except SpiffError as e:
        logger.warning("Spiff call failed: %s", e)
        raise HTTPException(status_code=502, detail="Spiff is unavailable") from e
    if form is None:
        return StartFormResponse(schema=None)
    return StartFormResponse(schema=form.schema, uiSchema=form.ui_schema)


@router.get(
    "/{case_system}/{case_id}/documents",
    response_model=CaseDocuments,
    summary="Dokumenterne på sagen (til dokumentvælgeren i startformularen)",
    description=(
        "Kræver adgang til selve sagen (ellers 404). Med SBSYS_CLIENT=testdata er det faste "
        "eksempeldokumenter; SBSYS-klienten lister endnu ikke dokumenter (501)."
    ),
)
def get_documents(
    case_system: str, case_id: str, az_ident: V2User, cases: CaseServiceDep
) -> CaseDocuments:
    try:
        documents = cases.list_documents(case_system, case_id, az_ident)
    except CaseAccessDenied as e:
        raise _NOT_FOUND from e
    except DocumentsUnavailable as e:
        raise HTTPException(status_code=501, detail="Documents are not available yet") from e
    except CaseSystemError as e:
        raise HTTPException(status_code=502, detail="Case system is unavailable") from e
    return CaseDocuments(
        documents=[CaseDocumentPublic(id=d.id, title=d.title, date=d.date) for d in documents]
    )


@router.post(
    "/{case_system}/{case_id}/runs",
    response_model=RunWithSteps,
    status_code=status.HTTP_201_CREATED,
    summary="Start et workflow på sagen",
)
def start_run(
    case_system: str,
    case_id: str,
    body: StartRunRequest,
    az_ident: V2User,
    cases: CaseServiceDep,
    runs: V2RunServiceDep,
    actions: ActionServiceDep,
) -> RunWithSteps | JSONResponse:
    """400 ved ukendt workflowtype, 404 uden adgang til selve sagen, 422 ved ugyldig startformular
    (``{"detail", "extraErrors"}``, intet oprettet), 502 hvis Spiff fejler."""
    try:
        run = cases.start_run(
            case_system, case_id, body.workflow, az_ident, actions.spiff, body.formData
        )
    except StartFormInvalid as e:
        return JSONResponse(
            status_code=422,
            content={
                "detail": "Startformularen er ikke udfyldt korrekt.",
                "extraErrors": e.extra_errors,
            },
        )
    except CaseAccessDenied as e:
        raise _NOT_FOUND from e
    except UnknownWorkflow as e:
        raise HTTPException(status_code=400, detail=f"Unknown workflow '{body.workflow}'") from e
    except SpiffError as e:
        logger.warning("Spiff call failed: %s", e)
        raise HTTPException(status_code=502, detail="Spiff is unavailable") from e
    loaded = runs.get_visible_run(run.id, az_ident)
    if loaded is None:  # brugeren kan se sagen; kørslen arver sagsadgangen
        raise _NOT_FOUND
    return runs.to_runs_with_steps([loaded], az_ident, actions)[0]
