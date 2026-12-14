"""Sager i API v2: sagslisten, sagssiden og start af workflows (kontraktens afsnit 4–5).

Sagens principaler (sagsbehandler, personer og sikkerhedsgrupper) hentes igen i
sagssystemet, når sagen eller en kørsel på den tilgås (``sync_principals``), så ændret
adgang i sagssystemet slår igennem. Lister bruger de gemte principaler.
"""

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, exists, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from app.core.config import settings
from app.integrations.case_system import (
    CaseNotFound,
    CasePrincipals,
    CaseSystem,
    CaseSystemError,
    get_case_system,
)
from app.integrations.spiff import SpiffClient
from app.models import Case, Process, ProcessRun, StepRunStatus, WorkflowType
from app.models.v2 import CaseV2, WorkflowTypePublic
from app.services.access_service import RunAccessService
from app.services.run_service import ProcessRunService, _escape_like, _parse_statuses
from app.services.v2_runs import live_steps, step_meta

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class CaseAccessDenied(Exception):
    """Sagen findes ikke, eller brugeren har ikke adgang (giver 404)."""


class UnknownWorkflow(Exception):
    """Workflowtypen findes ikke for sagssystemet (giver 400)."""


class CaseService:
    def __init__(self, db: Session):
        self.db = db
        self.access = RunAccessService(db)

    # --- Fælles ----------------------------------------------------------------------

    def _visible_runs_where(self, az_ident: str):
        """Betingelser for synlige, ikke slettede kørsler på ``case``-rækken."""
        return and_(
            ProcessRun.case_system == Case.case_system,
            ProcessRun.case_id == Case.case_id,
            ProcessRun.deleted_at.is_(None),
            self.access.accessible_clause(az_ident),
        )

    def _case_visible_clause(self, az_ident: str):
        """EXISTS: sagsadgang ELLER aktiv deltager på en kørsel på sagen."""
        via_access = self.access.case_access_clause(az_ident, Case.case_system, Case.case_id)
        via_participant = exists().where(
            ProcessRun.case_system == Case.case_system,
            ProcessRun.case_id == Case.case_id,
            ProcessRun.deleted_at.is_(None),
            self.access.participant_clause(az_ident),
        )
        return or_(via_access, via_participant)

    def _case_columns(self, az_ident: str):
        where = self._visible_runs_where(az_ident)
        run_count = select(func.count(ProcessRun.id)).where(where).correlate(Case).scalar_subquery()
        latest = (
            select(ProcessRun.id)
            .where(where)
            .order_by(ProcessRun.created_at.desc(), ProcessRun.id.desc())
            .limit(1)
            .correlate(Case)
            .scalar_subquery()
        )
        return run_count, latest

    def _to_case(self, case: Case, run_count: int, latest_id: int | None) -> CaseV2:
        latest = self.db.get(ProcessRun, latest_id) if latest_id else None
        return CaseV2(
            case_system=case.case_system,
            case_id=case.case_id,
            case_number=case.case_number,
            enhed=case.enhed,
            run_count=int(run_count or 0),
            latest_status=latest.status if latest else None,
            latest_run_at=latest.created_at if latest else None,
        )

    # --- GET /cases ----------------------------------------------------------------------

    def list_statement(
        self,
        az_ident: str,
        q: str | None = None,
        enhed: str | None = None,
        run_status: str | None = None,
    ):
        """Sager brugeren kan se, med antal synlige kørsler og seneste kørsel.

        Raises:
            ValueError: Ved en ugyldig run_status
        """
        run_count, latest = self._case_columns(az_ident)
        statement = select(Case, run_count.label("run_count"), latest.label("latest_run_id"))
        statement = statement.where(self._case_visible_clause(az_ident))
        if q and q.strip():
            like = f"%{_escape_like(q.strip())}%"
            statement = statement.where(
                or_(
                    Case.case_number.ilike(like, escape="\\"),
                    Case.case_id.ilike(like, escape="\\"),
                    Case.enhed.ilike(like, escape="\\"),
                )
            )
        if enhed:
            statement = statement.where(Case.enhed == enhed)
        if run_status:
            statuses = _parse_statuses(run_status)
            statement = statement.where(
                exists().where(self._visible_runs_where(az_ident), ProcessRun.status.in_(statuses))
            )
        latest_created = (
            select(func.max(ProcessRun.created_at))
            .where(self._visible_runs_where(az_ident))
            .correlate(Case)
            .scalar_subquery()
        )
        no_runs_last = func.coalesce(latest_created, Case.created_at)
        return statement.order_by(no_runs_last.desc(), Case.id.desc())

    def rows_to_cases(self, rows) -> list[CaseV2]:
        return [self._to_case(case, run_count, latest) for case, run_count, latest in rows]

    def get_case_v2(self, case: Case, az_ident: str) -> CaseV2:
        run_count, latest = self._case_columns(az_ident)
        row = self.db.exec(
            select(run_count, latest).select_from(Case).where(Case.id == case.id)
        ).one()
        return self._to_case(case, row[0], row[1])

    # --- PUT /cases/{case_system}/{case_ref} ------------------------------------------------

    def open_case(self, case_system: str, case_ref: str, az_ident: str) -> Case:
        """Find eller opret sagen, hent dens principaler og tjek adgang (kontraktens afsnit 5).

        Raises:
            CaseAccessDenied: Ukendt sagssystem/sag, eller brugeren har ikke adgang
            CaseSystemError: Sagssystemet fejlede for en sag, API'et ikke kender
        """
        system = get_case_system(case_system, self.db)
        if system is None:
            raise CaseAccessDenied()
        try:
            case_id = system.resolver.resolve(case_ref, system.client)
        except (CaseNotFound, ValueError) as e:
            raise CaseAccessDenied() from e

        case = self._find_case(case_system, case_id)
        if case is not None:
            self.sync_principals(case, system)
            if not self.access.can_see_case(az_ident, case_system, case_id):
                raise CaseAccessDenied()
            return case

        # Ukendt sag: hent principaler og sagsdata fra sagssystemet. Har brugeren ikke
        # adgang, gemmes intet.
        try:
            principals = system.client.get_principals(case_id)
            data = system.client.get_case(case_id)
        except CaseNotFound as e:
            raise CaseAccessDenied() from e
        if not self._covers(az_ident, principals) and not self.access.can_see_case(
            az_ident, case_system, case_id
        ):
            raise CaseAccessDenied()
        self.access.replace_case_principals(
            case_system, case_id, principals.users, principals.groups
        )
        return self._create_case(case_system, case_id, data.case_number, data.enhed, az_ident)

    def _covers(self, az_ident: str, principals: CasePrincipals) -> bool:
        """Om brugerens az-ident eller en af brugerens grupper står blandt principalerne."""
        mine = self.access.principals(az_ident)
        return az_ident in principals.users or bool(principals.groups & set(mine.groups))

    def sync_principals(self, case: Case, system: CaseSystem | None = None) -> None:
        """Hent sagens principaler i sagssystemet igen, hvis de gemte er for gamle.

        Er sagen væk i sagssystemet, fjernes alle principaler (ingen sagsadgang). Fejler
        sagssystemet, beholdes de gemte principaler, og fejlen logges.
        """
        max_age = settings.CASE_PRINCIPALS_MAX_AGE_SECONDS
        now = _now()
        if (
            max_age > 0
            and case.principals_synced_at is not None
            and now - case.principals_synced_at < timedelta(seconds=max_age)
        ):
            return
        system = system or get_case_system(case.case_system, self.db)
        if system is None:
            return
        try:
            principals = system.client.get_principals(case.case_id)
        except CaseNotFound:
            principals = CasePrincipals(frozenset(), frozenset())
        except CaseSystemError as e:
            logger.warning("Case principals not refreshed (case system error): %s", e)
            return
        self.access.replace_case_principals(
            case.case_system, case.case_id, principals.users, principals.groups
        )
        case.principals_synced_at = now
        self.db.add(case)
        self.db.commit()

    def sync_run_case(self, run_id: int) -> None:
        """Hent principalerne for kørslens sag igen (se ``sync_principals``), hvis API'et
        kender sagen."""
        run = self.db.get(ProcessRun, run_id)
        if run is None or not run.case_system or not run.case_id:
            return
        case = self._find_case(run.case_system, run.case_id)
        if case is not None:
            self.sync_principals(case)

    def _find_case(self, case_system: str, case_id: str) -> Case | None:
        return self.db.exec(
            select(Case).where(Case.case_system == case_system, Case.case_id == case_id)
        ).first()

    def _create_case(
        self,
        case_system: str,
        case_id: str,
        case_number: str | None,
        enhed: str | None,
        az_ident: str,
    ) -> Case:
        """Opret sagen. Vinder en samtidig forespørgsel, bruges dens række (unikt indeks)."""
        case = Case(
            case_system=case_system,
            case_id=case_id,
            case_number=case_number,
            enhed=enhed,
            created_by=az_ident,
            principals_synced_at=_now(),
        )
        self.db.add(case)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            existing = self._find_case(case_system, case_id)
            if existing is None:
                raise
            return existing
        self.db.refresh(case)
        return case

    def workflows(self, case_system: str) -> list[WorkflowTypePublic]:
        rows = self.db.exec(
            select(WorkflowType)
            .join(Process, Process.id == WorkflowType.process_id)
            .where(WorkflowType.case_system == case_system, Process.deleted_at.is_(None))
            .order_by(WorkflowType.label)
        ).all()
        return [WorkflowTypePublic.model_validate(row) for row in rows]

    # --- POST /cases/{case_system}/{case_id}/runs --------------------------------------------

    def start_run(
        self,
        case_system: str,
        case_id: str,
        workflow_key: str,
        az_ident: str,
        spiff: SpiffClient,
    ) -> ProcessRun:
        """Start et workflow på sagen: kørsel, step-runs og en Spiff-instans.

        Kørslen og step-runs gemmes i samme transaktion som Spiff-kaldet; fejler Spiff,
        rulles alt tilbage.

        Raises:
            CaseAccessDenied: Sagen er ukendt, eller brugeren kan ikke se den
            UnknownWorkflow: Workflowtypen findes ikke for sagssystemet
            SpiffError: Spiff fejlede
        """
        case = self._find_case(case_system, case_id)
        if case is None:
            raise CaseAccessDenied()
        self.sync_principals(case)
        if not self.access.can_see_case(az_ident, case_system, case_id):
            raise CaseAccessDenied()
        workflow = self.db.get(WorkflowType, workflow_key)
        if workflow is None or workflow.case_system != case_system:
            raise UnknownWorkflow(workflow_key)
        process = self.db.exec(
            select(Process)
            .where(Process.id == workflow.process_id, Process.deleted_at.is_(None))
            .options(selectinload(Process.steps))
        ).first()
        if process is None:
            raise UnknownWorkflow(workflow_key)

        run = ProcessRun(
            entity_id=(case.case_number or case.case_id)[:100],
            entity_name=None,
            process_id=process.id,
            case_system=case_system,
            case_id=case_id,
            meta={
                "enhed": case.enhed,
                "case_number": case.case_number,
                "workflow": workflow.key,
                "started_by": az_ident,
            },
        )
        if process.retention_months:
            run.scheduled_deletion_at = run.created_at + timedelta(
                days=30 * process.retention_months
            )
        self.db.add(run)
        self.db.flush()
        template = ProcessRunService(self.db)
        for step in process.steps:
            if step.deleted_at is None:
                self.db.add(template._create_step_run_from_template(run.id, step))
        self.db.flush()

        try:
            instance_id = spiff.start_instance(
                workflow.spiff_model,
                {
                    "run_id": run.id,
                    "case_system": case_system,
                    "case_id": case_id,
                    "case_number": case.case_number,
                    "enhed": case.enhed,
                    "started_by": az_ident,
                },
                message_name=workflow.spiff_message_name,
            )
        except Exception:
            self.db.rollback()
            raise
        run.spiff_instance_id = instance_id
        self.db.add(run)
        self.db.flush()
        # Midlertidig statussynkronisering: første step med en Spiff-task venter.
        first = next((s for s in live_steps(run) if step_meta(s).get("spiff_task_spec")), None)
        if first is not None:
            first.status = StepRunStatus.ACTION_REQUIRED
            self.db.add(first)
        self.db.commit()
        self.db.refresh(run)
        return run
