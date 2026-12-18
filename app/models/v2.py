"""Request- og response-skemaer for API v2 (se kontrakten ``docs/contract-api-v2.md``).

Stepstatus i v2 bruger kontraktens ordforråd. Databasen gemmer v1's værdier, og
``V2_STEP_STATUS`` oversætter: ``success`` hedder ``completed`` og ``optional`` hedder
``skipped``. De øvrige værdier er ens.
"""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.access import AccessSource
from app.models.enums import ProcessRunStatus, StepRunStatus

V2_STEP_STATUS: dict[StepRunStatus, str] = {
    StepRunStatus.PENDING: "pending",
    StepRunStatus.RUNNING: "running",
    StepRunStatus.ACTION_REQUIRED: "action_required",
    StepRunStatus.SUCCESS: "completed",
    StepRunStatus.FAILED: "failed",
    StepRunStatus.OPTIONAL: "skipped",
    StepRunStatus.CANCELLED: "cancelled",
}

# Sortering på step:<id>.status (kontraktens afsnit 3). cancelled er ikke nævnt i
# kontrakten og står efter skipped.
STEP_STATUS_SORT_ORDER: list[StepRunStatus] = [
    StepRunStatus.FAILED,
    StepRunStatus.ACTION_REQUIRED,
    StepRunStatus.RUNNING,
    StepRunStatus.PENDING,
    StepRunStatus.SUCCESS,
    StepRunStatus.OPTIONAL,
    StepRunStatus.CANCELLED,
]


def parse_step_status(value: str) -> StepRunStatus:
    """Oversæt en stepstatus fra v2 (eller v1) til databasens værdi.

    Raises:
        ValueError: Ved en ukendt status
    """
    raw = value.strip().lower()
    for db_status, name in V2_STEP_STATUS.items():
        if raw in (name, db_status.value):
            return db_status
    allowed = ", ".join(V2_STEP_STATUS.values())
    raise ValueError(f"Invalid step_status: '{value}'. Use one of {allowed}")


class _Model(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class Action(_Model):
    """En knap. ``ref`` er signeret af API'et og skal sendes uændret til execute."""

    ref: str
    label: str
    style: Literal["primary", "secondary"] = "primary"
    expects: Literal["view", "close"]


class ActionError(_Model):
    type: str
    description: str


class ActionElement(_Model):
    title: str
    description: str | None = None
    actions: list[Action] = Field(default_factory=list)
    error: ActionError | None = None


class OutcomeDetail(_Model):
    label: str
    value: str


class StepOutcome(_Model):
    """Hvad der blev besluttet i steppet. ``kind`` styrer farven, ``details`` er de felter
    fra formularen, modellen har valgt at vise."""

    value: str
    label: str
    kind: Literal["positive", "negative", "neutral"] = "neutral"
    by: str | None = None
    at: datetime | None = None
    details: list[OutcomeDetail] = Field(default_factory=list)


class StepV2(_Model):
    """Et step i en kørsel: v1's step-run-felter plus ikon og handlinger."""

    id: int
    step_id: int | None = None
    step_index: int | None = None
    name: str | None = None
    status: str
    started_at: datetime | None = None
    finished_at: datetime | None = None
    can_rerun: bool = False
    failure: dict[str, Any] | None = None
    outcome: StepOutcome | None = None
    due_date: date | None = Field(default=None, description="Steppets tidsfrist")
    overdue: bool = Field(
        default=False, description="Steppet venter, og tidsfristen er overskredet"
    )
    icon: str | None = None
    action_element: ActionElement | None = None


class CurrentStep(_Model):
    """Det step, kørslen står ved. ``index`` tæller fra 1."""

    index: int
    total: int
    name: str | None = None
    status: str


class RunAccess(_Model):
    sources: list[AccessSource] = Field(default_factory=list)


class RunRow(_Model):
    id: int
    process_id: int | None = None
    process_name: str | None = None
    entity_id: str
    entity_name: str | None = None
    status: ProcessRunStatus
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime
    meta: dict[str, Any] = Field(default_factory=dict)
    case_system: str | None = None
    case_id: str | None = None
    started_by: str | None = Field(
        default=None, description="az-ident på den, der startede kørslen"
    )
    step_counts: dict[str, int] = Field(default_factory=dict)
    current_step: CurrentStep | None = None
    outcome: StepOutcome | None = Field(
        default=None, description="Gennemført kørsel: udfaldet af det seneste step med et udfald"
    )
    deadline: date | None = Field(
        default=None, description="Sidste tidsfrist blandt kørslens steps"
    )
    overdue: bool = Field(default=False, description="Et ventende step har overskredet sin frist")
    access: RunAccess = Field(default_factory=RunAccess)


class RunWithSteps(RunRow):
    steps: list[StepV2] = Field(default_factory=list)


class CaseV2(_Model):
    case_system: str
    case_id: str
    case_number: str | None = None
    enhed: str | None = None
    navn: str | None = None
    run_count: int = 0
    latest_status: ProcessRunStatus | None = None
    latest_run_at: datetime | None = None


class WorkflowTypePublic(_Model):
    key: str
    label: str
    process_id: int


class CasePage(_Model):
    """Svaret fra ``PUT /cases/{case_system}/{case_ref}``."""

    case: CaseV2
    runs: list[RunRow]
    workflows: list[WorkflowTypePublic]


class StartRunRequest(BaseModel):
    workflow: str = Field(min_length=1, max_length=100)
    formData: dict[str, Any] | None = Field(  # noqa: N815 (kontraktens navn)
        default=None, description="Startformularens data, hvis workflowtypen har en"
    )


class StartFormResponse(_Model):
    """``GET /cases/{system}/{case_id}/workflows/{key}/start-form``. ``schema`` er null,
    hvis workflowtypen ikke har en startformular."""

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)

    schema_: dict[str, Any] | None = Field(default=None, alias="schema")
    uiSchema: dict[str, Any] = Field(default_factory=dict)  # noqa: N815


class CaseRef(_Model):
    case_system: str
    case_id: str


class UserAccessSummary(_Model):
    """``GET /me/access``."""

    az_ident: str
    groups: list[str] = Field(default_factory=list)
    cases: list[CaseRef]
    participant_runs: list[int]
    visible_run_count: int


class LoginResult(_Model):
    """``POST /me/login``: brugerens sikkerhedsgrupper efter et nyt opslag."""

    az_ident: str
    groups: list[str]
    group_lookup_failed: bool = False


class RunFilterParams(BaseModel):
    """Fælles filtre (kontraktens afsnit 3). Bruges som query og som filter-objekt."""

    model_config = ConfigDict(extra="forbid")

    process_id: str | int | None = None
    run_status: str | None = None
    step_status: str | None = None
    q: str | None = None
    failed_at: int | None = None
    meta_filter: list[str] | None = None
    case_system: str | None = None
    case_id: str | None = None
    created_after: str | None = None
    created_before: str | None = None
    started_after: str | None = None
    started_before: str | None = None
    finished_after: str | None = None
    finished_before: str | None = None
    overdue: bool | None = None
    my_tasks: bool | None = None
    order_by: str = "created_at"
    sort_direction: Literal["asc", "desc"] = "desc"


class CaseDocumentPublic(_Model):
    id: str
    title: str
    date: str | None = None


class CaseDocuments(_Model):
    """``GET /cases/{case_system}/{case_id}/documents``."""

    documents: list[CaseDocumentPublic]


class CountsRequest(BaseModel):
    filters: RunFilterParams = Field(default_factory=RunFilterParams)
    buckets: dict[str, RunFilterParams] = Field(default_factory=dict)


class FacetValue(_Model):
    value: str
    label: str
    count: int


class ExecuteRequest(BaseModel):
    ref: str = Field(min_length=1)
    formData: dict[str, Any] = Field(default_factory=dict)  # noqa: N815 (kontraktens navn)


class ActionView(_Model):
    title: str
    subtitle: str | None = None
    schema_: dict[str, Any] = Field(default_factory=dict, alias="schema")
    uiSchema: dict[str, Any] = Field(default_factory=dict)  # noqa: N815
    formData: dict[str, Any] = Field(default_factory=dict)  # noqa: N815
    extraErrors: dict[str, Any] | None = None  # noqa: N815
    actions: list[Action] = Field(default_factory=list)

    model_config = ConfigDict(populate_by_name=True, from_attributes=True)


class ViewResponse(_Model):
    type: Literal["view"] = "view"
    view: ActionView


class CloseResponse(_Model):
    type: Literal["close"] = "close"
    message: str | None = None


class RedirectResponse(_Model):
    type: Literal["redirect"] = "redirect"
    url: str


ActionResponse = ViewResponse | CloseResponse | RedirectResponse
