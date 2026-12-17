"""Kørsler i API v2: filtre, rækker, steps, tællinger og facetter.

Alle forespørgsler begrænses af ``RunAccessService.accessible_clause``, så sider,
total, tællinger og facetter kun tæller kørsler, brugeren kan se.
"""

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlalchemy import func, literal_column
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from app.models import Process, ProcessRun, ProcessStepRun, StepRunStatus
from app.models.enums import ProcessRunStatus
from app.models.v2 import (
    V2_STEP_STATUS,
    CountsRequest,
    CurrentStep,
    FacetValue,
    RunFilterParams,
    RunRow,
    RunWithSteps,
    StepV2,
)
from app.services.access_service import RunAccessService
from app.services.run_service import (
    ProcessRunService,
    json_path,
    meta_json_value,
    parse_process_ids,
)

if TYPE_CHECKING:
    from app.services.actions import ActionService

# Statusser, der gør et step til "det aktuelle", i prioriteret rækkefølge.
_CURRENT_PRIORITY = (StepRunStatus.FAILED, StepRunStatus.ACTION_REQUIRED, StepRunStatus.RUNNING)


def live_steps(run: ProcessRun) -> list[ProcessStepRun]:
    """Kørslens ikke-slettede step-runs i stepenes rækkefølge."""
    steps = [step for step in run.steps if step.deleted_at is None]
    return sorted(steps, key=lambda s: (s.step_index if s.step_index is not None else 0, s.id))


def step_meta(step_run: ProcessStepRun) -> dict:
    return (step_run.step.meta if step_run.step and step_run.step.meta else {}) or {}


def current_step(steps: list[ProcessStepRun]) -> CurrentStep | None:
    """Det step, kørslen står ved: første fejlede/ventende/kørende, ellers første pending."""
    chosen = None
    for wanted in _CURRENT_PRIORITY:
        chosen = next((s for s in steps if s.status == wanted), None)
        if chosen:
            break
    if chosen is None:
        chosen = next((s for s in steps if s.status == StepRunStatus.PENDING), None)
    if chosen is None:
        return None
    return CurrentStep(
        index=steps.index(chosen) + 1,
        total=len(steps),
        name=chosen.step.name if chosen.step else None,
        status=V2_STEP_STATUS[chosen.status],
    )


def run_outcome(run: ProcessRun, steps: list[ProcessStepRun]) -> dict | None:
    """Kørslens udfald: seneste step med et udfald. None, til kørslen er gennemført."""
    if run.status != ProcessRunStatus.COMPLETED:
        return None
    return next((s.outcome for s in reversed(steps) if s.outcome), None)


class V2RunService:
    """Læsning af kørsler for én bruger."""

    def __init__(self, db: Session):
        self.db = db
        self.access = RunAccessService(db)
        self.runs = ProcessRunService(db)

    # --- Forespørgsler ------------------------------------------------------------

    def statement(self, params: RunFilterParams, az_ident: str, *, sort: bool = True):
        """``select(ProcessRun)`` med filtre, adgang og (valgfrit) sortering.

        Raises:
            ValueError: Ved ugyldige filterværdier
        """
        statement = self.runs.build_filtered_statement(
            process_ids=parse_process_ids(params.process_id),
            status=params.run_status,
            step_status=params.step_status,
            q=params.q,
            failed_at=params.failed_at,
            meta_filter=params.meta_filter,
            case_system=params.case_system,
            case_id=params.case_id,
            created_after=params.created_after,
            created_before=params.created_before,
            started_after=params.started_after,
            started_before=params.started_before,
            finished_after=params.finished_after,
            finished_before=params.finished_before,
            order_by=params.order_by,
            sort_direction=params.sort_direction,
            include_deleted=False,
            include_neutralized=True,
            sort=sort,
        )
        return self.access.filter_statement(statement, az_ident)

    @staticmethod
    def with_loading(statement):
        return statement.options(
            selectinload(ProcessRun.steps).selectinload(ProcessStepRun.step),
            selectinload(ProcessRun.process),
        )

    def get_visible_run(self, run_id: int, az_ident: str) -> ProcessRun | None:
        statement = self.with_loading(
            select(ProcessRun).where(
                ProcessRun.id == run_id,
                ProcessRun.deleted_at.is_(None),
                self.access.accessible_clause(az_ident),
            )
        )
        return self.db.exec(statement).first()

    def visible_runs_for_case(
        self, case_system: str, case_id: str, az_ident: str
    ) -> list[ProcessRun]:
        statement = self.with_loading(
            select(ProcessRun)
            .where(
                ProcessRun.case_system == case_system,
                ProcessRun.case_id == case_id,
                ProcessRun.deleted_at.is_(None),
                self.access.accessible_clause(az_ident),
            )
            .order_by(ProcessRun.created_at.desc(), ProcessRun.id.desc())
        )
        return list(self.db.exec(statement).all())

    # --- Svarformer ------------------------------------------------------------------

    def to_rows(self, runs: Sequence[ProcessRun], az_ident: str) -> list[RunRow]:
        info = self.access.access_info(az_ident, runs)
        rows = []
        for run in runs:
            steps = live_steps(run)
            counts = {name: 0 for name in V2_STEP_STATUS.values()}
            for step in steps:
                counts[V2_STEP_STATUS[step.status]] += 1
            rows.append(
                RunRow(
                    id=run.id,
                    process_id=run.process_id,
                    process_name=run.process.name if run.process else None,
                    entity_id=run.entity_id,
                    entity_name=run.entity_name,
                    status=run.status,
                    started_at=run.started_at,
                    finished_at=run.finished_at,
                    created_at=run.created_at,
                    meta=run.meta or {},
                    case_system=run.case_system,
                    case_id=run.case_id,
                    step_counts=counts,
                    current_step=current_step(steps),
                    outcome=run_outcome(run, steps),
                    access=info[run.id],
                )
            )
        return rows

    def to_runs_with_steps(
        self, runs: Sequence[ProcessRun], az_ident: str, actions: "ActionService"
    ) -> list[RunWithSteps]:
        elements = actions.action_elements(runs, az_ident)
        result = []
        for run, row in zip(runs, self.to_rows(runs, az_ident), strict=True):
            steps = [
                StepV2(
                    id=step.id,
                    step_id=step.step_id,
                    step_index=step.step_index,
                    name=step.step.name if step.step else None,
                    status=V2_STEP_STATUS[step.status],
                    started_at=step.started_at,
                    finished_at=step.finished_at,
                    can_rerun=step.can_rerun,
                    failure=step.failure,
                    outcome=step.outcome,
                    icon=step_meta(step).get("icon"),
                    action_element=elements.get(step.id),
                )
                for step in live_steps(run)
            ]
            result.append(RunWithSteps(**row.model_dump(), steps=steps))
        return result

    # --- Tællinger og facetter --------------------------------------------------------

    def counts(self, request: CountsRequest, az_ident: str) -> dict[str, int]:
        """Antal synlige kørsler pr. spand: fælles filtre AND spandens filtre.

        Raises:
            ValueError: Ved ugyldige filterværdier
        """
        base = self.statement(request.filters, az_ident, sort=False)
        result = {}
        for name, bucket in request.buckets.items():
            extra = self.runs.build_filtered_statement(
                process_ids=parse_process_ids(bucket.process_id),
                status=bucket.run_status,
                step_status=bucket.step_status,
                q=bucket.q,
                failed_at=bucket.failed_at,
                meta_filter=bucket.meta_filter,
                case_system=bucket.case_system,
                case_id=bucket.case_id,
                created_after=bucket.created_after,
                created_before=bucket.created_before,
                started_after=bucket.started_after,
                started_before=bucket.started_before,
                finished_after=bucket.finished_after,
                finished_before=bucket.finished_before,
                include_neutralized=True,
                sort=False,
            )
            statement = select(func.count(ProcessRun.id)).where(base.whereclause, extra.whereclause)
            result[name] = int(self.db.exec(statement).one())
        return result

    def facet_statement(self, field: str, params: RunFilterParams, az_ident: str):
        """SELECT værdi(er) og antal for ``process_id`` eller ``meta.<felt>``.

        Raises:
            ValueError: Ved et ukendt felt eller ugyldige filterværdier
        """
        where = self.statement(params, az_ident, sort=False).whereclause
        count = func.count(ProcessRun.id).label("n")
        if field == "process_id":
            return (
                select(ProcessRun.process_id, Process.name, count)
                .join(Process, Process.id == ProcessRun.process_id)
                .where(where)
                .group_by(ProcessRun.process_id, Process.name)
                .order_by(count.desc(), Process.name)
            )
        if field.startswith("meta."):
            value = literal_column(meta_json_value(json_path(field[len("meta.") :])))
            return (
                select(value.label("value"), count)
                .select_from(ProcessRun)
                .where(where, value.is_not(None))
                .group_by(value)
                .order_by(count.desc(), value)
            )
        raise ValueError("Invalid field: use process_id or meta.<field>")

    def facets(self, field: str, params: RunFilterParams, az_ident: str) -> list[FacetValue]:
        """Værdier og antal blandt synlige kørsler, flest først.

        Raises:
            ValueError: Ved et ukendt felt eller ugyldige filterværdier
        """
        rows = self.db.exec(self.facet_statement(field, params, az_ident)).all()
        if field == "process_id":
            return [
                FacetValue(value=str(pid), label=name or str(pid), count=int(n))
                for pid, name, n in rows
            ]
        return [FacetValue(value=str(v), label=str(v), count=int(n)) for v, n in rows]
