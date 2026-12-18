"""Admin-vedligeholdelse til API v2: sagens principaler, testdata for sagssystemet og
gruppeopslaget, workflowtyper, steps' v2-opsætning (``process_step.meta``),
notifikationsregler, udbakken, gruppepostkasser og afstemning af en kørsel mod Spiff.

Alle endpoints kræver en admin-nøgle.
"""

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from sqlmodel import delete, select

from app.api.dependencies import RequireAdminKey, RunAccessServiceDep
from app.db.database import SessionDep
from app.integrations.spiff import SpiffClient, SpiffError, get_spiff_client
from app.models import (
    CasePrincipalRow,
    GroupMailbox,
    GroupMailboxRow,
    MockCaseCreate,
    MockCaseSystemCase,
    MockGroupMembers,
    MockSecurityGroupMember,
    NotificationEvent,
    NotificationOutbox,
    NotificationPublic,
    NotificationRecipients,
    NotificationRule,
    NotificationRuleIn,
    NotificationRulePublic,
    OutboxStatus,
    PrincipalType,
    Process,
    ProcessRun,
    ProcessStep,
    WorkflowType,
    WorkflowTypeCreate,
    normalize_az_ident,
    normalize_group_key,
)
from app.models.notifications import naive_utc_now
from app.services import notifications, spiff_sync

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


# --- Notifikationer ----------------------------------------------------------------------


def _live_process(session, process_id: int) -> Process:
    process = session.get(Process, process_id)
    if process is None or process.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"Process {process_id} not found")
    return process


def _rule_public(rule: NotificationRule) -> NotificationRulePublic:
    return NotificationRulePublic.model_validate(rule, from_attributes=True)


@router.get(
    "/processes/{process_id}/notification-rules",
    response_model=list[NotificationRulePublic],
    summary="[Admin] Processens notifikationsregler",
)
def get_notification_rules(
    process_id: int, session: SessionDep, admin_key: RequireAdminKey
) -> list[NotificationRulePublic]:
    _live_process(session, process_id)
    rules = session.exec(
        select(NotificationRule)
        .where(NotificationRule.process_id == process_id)
        .order_by(NotificationRule.id)
    ).all()
    return [_rule_public(rule) for rule in rules]


@router.put(
    "/processes/{process_id}/notification-rules",
    response_model=list[NotificationRulePublic],
    summary="[Admin] Erstat processens notifikationsregler",
    description=(
        "Hele listen erstattes; ``[]`` fjerner alle regler. ``event``: step_ready, "
        "run_started, due_soon, overdue, run_completed. ``recipients``: assignees "
        "(deltagere med act på steppet), run_starter, address (kræver ``address``). "
        "``case_worker`` afvises: sagens principaler har endnu ingen rolle. "
        "``offset_days`` (dage før fristen) bruges kun med due_soon (standard 1). "
        "``template`` er en valgfri brødtekst med {process}, {step}, {case_number}, "
        "{due_date} og {link}."
    ),
)
def put_notification_rules(
    process_id: int,
    session: SessionDep,
    admin_key: RequireAdminKey,
    rules: list[NotificationRuleIn] = Body(...),
) -> list[NotificationRulePublic]:
    _live_process(session, process_id)
    step_ids = set(
        session.exec(
            select(ProcessStep.id).where(
                ProcessStep.process_id == process_id, ProcessStep.deleted_at.is_(None)
            )
        ).all()
    )
    for index, rule in enumerate(rules):
        where = f"rules[{index}]"
        if rule.recipients == NotificationRecipients.CASE_WORKER:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{where}: case_worker er ikke understøttet endnu "
                    "(sagens principaler har ingen rolle, der udpeger sagsbehandleren)"
                ),
            )
        if rule.recipients == NotificationRecipients.ADDRESS and not (rule.address or "").strip():
            raise HTTPException(status_code=400, detail=f"{where}: address mangler")
        if rule.recipients != NotificationRecipients.ADDRESS and rule.address:
            raise HTTPException(
                status_code=400, detail=f"{where}: address bruges kun med recipients=address"
            )
        if rule.offset_days is not None and rule.event != NotificationEvent.DUE_SOON:
            raise HTTPException(
                status_code=400, detail=f"{where}: offset_days bruges kun med due_soon"
            )
        if rule.step_id is not None and rule.step_id not in step_ids:
            raise HTTPException(
                status_code=400, detail=f"{where}: step {rule.step_id} hører ikke til processen"
            )
    session.exec(delete(NotificationRule).where(NotificationRule.process_id == process_id))
    now = naive_utc_now()
    created = []
    for rule in rules:
        row = NotificationRule(
            process_id=process_id,
            **rule.model_dump(),
            created_at=now,
            updated_at=now,
        )
        if row.address:
            row.address = row.address.strip()
        session.add(row)
        created.append(row)
    session.commit()
    for row in created:
        session.refresh(row)
    return [_rule_public(row) for row in created]


@router.get(
    "/notifications",
    response_model=list[NotificationPublic],
    summary="[Admin] Udbakken (sendte, ventende og fejlede beskeder)",
)
def list_notifications(
    session: SessionDep,
    admin_key: RequireAdminKey,
    status_filter: OutboxStatus | None = Query(None, alias="status"),
    run_id: int | None = Query(None),
    event: NotificationEvent | None = Query(None),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> list[NotificationPublic]:
    statement = select(NotificationOutbox)
    if status_filter is not None:
        statement = statement.where(NotificationOutbox.status == status_filter)
    if run_id is not None:
        statement = statement.where(NotificationOutbox.run_id == run_id)
    if event is not None:
        statement = statement.where(NotificationOutbox.event == event)
    rows = session.exec(
        statement.order_by(NotificationOutbox.id.desc()).offset(offset).limit(limit)
    ).all()
    return [NotificationPublic.model_validate(row, from_attributes=True) for row in rows]


@router.post(
    "/notifications/{notification_id}/resend",
    response_model=NotificationPublic,
    summary="[Admin] Send en fejlet besked igen",
    description="Beskeden sættes i kø igen med nulstillede forsøg. 409 hvis den ikke er fejlet.",
)
def resend_notification(
    notification_id: int, session: SessionDep, admin_key: RequireAdminKey
) -> NotificationPublic:
    row = session.get(NotificationOutbox, notification_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Notification {notification_id} not found")
    if row.status != OutboxStatus.FAILED:
        raise HTTPException(status_code=409, detail="Kun fejlede beskeder kan sendes igen")
    row = notifications.resend(session, row)
    return NotificationPublic.model_validate(row, from_attributes=True)


@router.get(
    "/group-mailboxes",
    response_model=list[GroupMailboxRow],
    summary="[Admin] Postkasser for sikkerhedsgrupper",
)
def list_group_mailboxes(session: SessionDep, admin_key: RequireAdminKey) -> list[GroupMailboxRow]:
    rows = session.exec(select(GroupMailbox).order_by(GroupMailbox.group_key)).all()
    return [GroupMailboxRow.model_validate(row, from_attributes=True) for row in rows]


@router.put(
    "/group-mailboxes",
    response_model=GroupMailboxRow,
    summary="[Admin] Opret eller ret en gruppes postkasse",
)
def put_group_mailbox(
    body: GroupMailboxRow, session: SessionDep, admin_key: RequireAdminKey
) -> GroupMailboxRow:
    try:
        key = normalize_group_key(body.group_key)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    if "@" not in body.email:
        raise HTTPException(status_code=400, detail="email skal være en mailadresse")
    row = session.get(GroupMailbox, key) or GroupMailbox(group_key=key, email=body.email)
    row.email = body.email.strip()
    row.name = body.name
    session.add(row)
    session.commit()
    return GroupMailboxRow(group_key=key, email=row.email, name=row.name)


@router.delete(
    "/group-mailboxes/{group_key}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="[Admin] Fjern en gruppes postkasse",
)
def delete_group_mailbox(group_key: str, session: SessionDep, admin_key: RequireAdminKey) -> None:
    row = session.get(GroupMailbox, group_key)
    if row is None:
        raise HTTPException(status_code=404, detail=f"Group mailbox {group_key} not found")
    session.delete(row)
    session.commit()


# --- Afstemning mod Spiff ------------------------------------------------------------------


@router.post(
    "/runs/{run_id}/reconcile",
    response_model=dict[str, int],
    summary="[Admin] Afstem en kørsel mod Spiff nu",
    description="Læser instansens task-info og status i Spiff og retter step-status. "
    "502 hvis Spiff ikke svarer.",
)
def reconcile_run_now(
    run_id: int,
    session: SessionDep,
    admin_key: RequireAdminKey,
    spiff: SpiffClient = Depends(get_spiff_client),
) -> dict[str, int]:
    run = session.get(ProcessRun, run_id)
    if run is None or run.deleted_at is not None:
        raise HTTPException(status_code=404, detail=f"Process run {run_id} not found")
    try:
        changed = spiff_sync.reconcile_run(session, spiff, run_id)
    except SpiffError as e:
        raise HTTPException(status_code=502, detail="Spiff is unavailable") from e
    return {"changed": changed}
