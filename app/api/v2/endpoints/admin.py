"""Admin-vedligeholdelse til API v2: sagsadgang, testdata for sagssystemet og workflowtyper.

Alle endpoints kræver en admin-nøgle.
"""

from fastapi import APIRouter, HTTPException, Query, status
from sqlmodel import select

from app.api.dependencies import RequireAdminKey, RunAccessServiceDep
from app.db.database import SessionDep
from app.models import (
    CaseAccessRow,
    MockCaseCreate,
    MockCaseSystemCase,
    Process,
    WorkflowType,
    WorkflowTypeCreate,
    normalize_az_ident,
)

router = APIRouter()


@router.get("/case-access", response_model=list[CaseAccessRow], summary="[Admin] List sagsadgang")
def list_case_access(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    az_ident: str | None = Query(None),
    case_system: str | None = Query(None),
) -> list[CaseAccessRow]:
    try:
        rows = access.list_case_access(az_ident, case_system)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return [CaseAccessRow.model_validate(row, from_attributes=True) for row in rows]


@router.post(
    "/case-access",
    response_model=CaseAccessRow,
    status_code=status.HTTP_201_CREATED,
    summary="[Admin] Giv en bruger adgang til en sag",
)
def add_case_access(
    body: CaseAccessRow, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> CaseAccessRow:
    try:
        row = access.add_case_access(body.case_system, body.case_id, body.az_ident)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return CaseAccessRow.model_validate(row, from_attributes=True)


@router.delete(
    "/case-access", status_code=status.HTTP_204_NO_CONTENT, summary="[Admin] Fjern sagsadgang"
)
def remove_case_access(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    case_system: str = Query(...),
    case_id: str = Query(...),
    az_ident: str = Query(...),
) -> None:
    try:
        access.remove_case_access(case_system, case_id, az_ident)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.put(
    "/mock-cases",
    response_model=MockCaseCreate,
    summary="[Admin] Opret eller erstat en sag i sagssystemets testdata",
)
def put_mock_case(
    body: MockCaseCreate, session: SessionDep, admin_key: RequireAdminKey
) -> MockCaseCreate:
    try:
        access = sorted({normalize_az_ident(az) for az in body.access})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    row = session.get(MockCaseSystemCase, (body.case_system, body.case_id)) or MockCaseSystemCase(
        case_system=body.case_system, case_id=body.case_id, case_number=body.case_number
    )
    row.case_number = body.case_number
    row.enhed = body.enhed
    row.title = body.title
    row.access = access
    session.add(row)
    session.commit()
    return MockCaseCreate(**{**body.model_dump(), "access": access})


@router.get(
    "/workflow-types", response_model=list[WorkflowTypeCreate], summary="[Admin] Workflowtyper"
)
def list_workflow_types(
    session: SessionDep, admin_key: RequireAdminKey
) -> list[WorkflowTypeCreate]:
    rows = session.exec(select(WorkflowType).order_by(WorkflowType.key)).all()
    return [WorkflowTypeCreate.model_validate(row, from_attributes=True) for row in rows]


@router.put(
    "/workflow-types", response_model=WorkflowTypeCreate, summary="[Admin] Opret/ret workflowtype"
)
def put_workflow_type(
    body: WorkflowTypeCreate, session: SessionDep, admin_key: RequireAdminKey
) -> WorkflowTypeCreate:
    if session.get(Process, body.process_id) is None:
        raise HTTPException(status_code=400, detail=f"Process {body.process_id} not found")
    row = session.get(WorkflowType, body.key) or WorkflowType(**body.model_dump())
    for key, value in body.model_dump().items():
        setattr(row, key, value)
    session.add(row)
    session.commit()
    return body
