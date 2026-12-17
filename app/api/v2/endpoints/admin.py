"""Admin-vedligeholdelse til API v2: sagens principaler, testdata for sagssystemet og
gruppeopslaget, workflowtyper og steps' v2-opsætning (``process_step.meta``).

Alle endpoints kræver en admin-nøgle.
"""

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, status
from sqlmodel import delete, select

from app.api.dependencies import RequireAdminKey, RunAccessServiceDep
from app.db.database import SessionDep
from app.models import (
    CasePrincipalRow,
    MockCaseCreate,
    MockCaseSystemCase,
    MockGroupMembers,
    MockSecurityGroupMember,
    PrincipalType,
    Process,
    ProcessStep,
    WorkflowType,
    WorkflowTypeCreate,
    normalize_az_ident,
    normalize_group_key,
)

router = APIRouter()


@router.get(
    "/case-principals",
    response_model=list[CasePrincipalRow],
    summary="[Admin] List sagens principaler",
)
def list_case_principals(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    case_system: str | None = Query(None),
    case_id: str | None = Query(None),
    principal: str | None = Query(None, description="az-ident eller gruppenøgle"),
) -> list[CasePrincipalRow]:
    rows = access.list_case_principals(case_system, case_id, principal)
    return [CasePrincipalRow.model_validate(row, from_attributes=True) for row in rows]


@router.post(
    "/case-principals",
    response_model=CasePrincipalRow,
    status_code=status.HTTP_201_CREATED,
    summary="[Admin] Giv en person eller sikkerhedsgruppe adgang til en sag",
    description=(
        "Bemærk: sagens principaler hentes igen i sagssystemet, når sagen tilgås, og "
        "erstatter da rækker, der er sat her."
    ),
)
def add_case_principal(
    body: CasePrincipalRow, access: RunAccessServiceDep, admin_key: RequireAdminKey
) -> CasePrincipalRow:
    try:
        row = access.add_case_principal(
            body.case_system, body.case_id, body.principal_type, body.principal
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return CasePrincipalRow.model_validate(row, from_attributes=True)


@router.delete(
    "/case-principals",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Admin] Fjern en principal fra en sag",
)
def remove_case_principal(
    access: RunAccessServiceDep,
    admin_key: RequireAdminKey,
    case_system: str = Query(...),
    case_id: str = Query(...),
    principal: str = Query(...),
    principal_type: PrincipalType = Query(PrincipalType.USER),
) -> None:
    try:
        access.remove_case_principal(case_system, case_id, principal_type, principal)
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
        groups = sorted({normalize_group_key(g) for g in body.groups})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    row = session.get(MockCaseSystemCase, (body.case_system, body.case_id)) or MockCaseSystemCase(
        case_system=body.case_system, case_id=body.case_id, case_number=body.case_number
    )
    row.case_number = body.case_number
    row.enhed = body.enhed
    row.title = body.title
    row.navn = body.navn
    row.access = access
    row.groups = groups
    session.add(row)
    session.commit()
    return MockCaseCreate(**{**body.model_dump(), "access": access, "groups": groups})


@router.get(
    "/mock-groups",
    response_model=list[MockGroupMembers],
    summary="[Admin] Sikkerhedsgrupper i gruppeopslagets testdata",
)
def list_mock_groups(session: SessionDep, admin_key: RequireAdminKey) -> list[MockGroupMembers]:
    rows = session.exec(
        select(MockSecurityGroupMember).order_by(
            MockSecurityGroupMember.group_key, MockSecurityGroupMember.az_ident
        )
    ).all()
    groups: dict[str, list[str]] = {}
    for row in rows:
        groups.setdefault(row.group_key, []).append(row.az_ident)
    return [MockGroupMembers(group_key=k, members=v) for k, v in groups.items()]


@router.put(
    "/mock-groups",
    response_model=MockGroupMembers,
    summary="[Admin] Opret eller erstat en sikkerhedsgruppe i gruppeopslagets testdata",
    description="Ændringer slår igennem for en bruger ved næste login.",
)
def put_mock_group(
    body: MockGroupMembers, session: SessionDep, admin_key: RequireAdminKey
) -> MockGroupMembers:
    try:
        key = normalize_group_key(body.group_key)
        members = sorted({normalize_az_ident(az) for az in body.members})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    session.exec(delete(MockSecurityGroupMember).where(MockSecurityGroupMember.group_key == key))
    for az in members:
        session.add(MockSecurityGroupMember(group_key=key, az_ident=az))
    session.commit()
    return MockGroupMembers(group_key=key, members=members)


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


# --- Steps' v2-opsætning ------------------------------------------------------------------

_STEP_META_DOC = (
    "Steppets v2-opsætning (``process_step.meta``), som v1 ikke viser. Kendte nøgler: "
    "``spiff_task_spec`` (BPMN-id'et på Spiff-tasken, der hører til steppet), "
    "``assign_from_start_field`` (felt i startformularen, hvis az-ident bliver deltager "
    "med ``act`` på steppet), ``assign_group_from_start_field`` (felt i startformularen med "
    "id'et på den sikkerhedsgruppe i SBSYS, der bliver deltager med ``act``), "
    "``due_from_start_field`` (datofelt i startformularen med steppets tidsfrist) "
    "og ``icon`` (SVG)."
)


def _live_step(session, step_id: int) -> ProcessStep:
    step = session.get(ProcessStep, step_id)
    if step is None or step.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"Step {step_id} not found")
    return step


@router.get(
    "/steps/{step_id}/meta",
    response_model=dict[str, Any],
    summary="[Admin] Steppets v2-opsætning",
    description=_STEP_META_DOC,
)
def get_step_meta(step_id: int, session: SessionDep, admin_key: RequireAdminKey) -> dict[str, Any]:
    return dict(_live_step(session, step_id).meta or {})


@router.put(
    "/steps/{step_id}/meta",
    response_model=dict[str, Any],
    summary="[Admin] Erstat steppets v2-opsætning",
    description=_STEP_META_DOC + " Hele objektet erstattes; ``{}`` fjerner opsætningen.",
)
def put_step_meta(
    step_id: int,
    session: SessionDep,
    admin_key: RequireAdminKey,
    meta: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    step = _live_step(session, step_id)
    for key in (
        "spiff_task_spec",
        "assign_from_start_field",
        "assign_group_from_start_field",
        "due_from_start_field",
        "icon",
    ):
        if key in meta and meta[key] is not None and not isinstance(meta[key], str):
            raise HTTPException(status_code=400, detail=f"meta.{key} must be a string")
    step.meta = dict(meta) or None
    session.add(step)
    session.commit()
    session.refresh(step)
    return dict(step.meta or {})
