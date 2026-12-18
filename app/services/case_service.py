"""Sager i API v2: sagslisten, sagssiden og start af workflows (kontraktens afsnit 4–5).

Sagens principaler (sagsbehandler, personer og sikkerhedsgrupper) hentes igen i
sagssystemet, når sagen eller en kørsel på den tilgås (``sync_principals``), så ændret
adgang i sagssystemet slår igennem. Lister bruger de gemte principaler.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from typing import Any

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
    DocumentsUnavailable,
    get_case_system,
)
from app.integrations.spiff import SpiffClient
from app.models import (
    Case,
    ParticipantAccess,
    PrincipalType,
    Process,
    ProcessRun,
    ProcessRunParticipant,
    ProcessStep,
    WorkflowType,
    normalize_az_ident,
    normalize_group_key,
)
from app.models.v2 import CaseV2, WorkflowTypePublic
from app.services import form_cache, notifications
from app.services.access_service import RunAccessService
from app.services.run_service import ProcessRunService, _escape_like, _parse_statuses
from app.services.spiff_sync import reconcile_quietly
from app.validation.forms import to_error_schema, validate_form

logger = logging.getLogger(__name__)

# uiSchema-widget for et felt med dokumenter fra sagen (en liste af dokument-id'er).
DOCUMENTS_WIDGET = "sbsys-documents"


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class CaseAccessDenied(Exception):
    """Sagen findes ikke, eller brugeren har ikke adgang (giver 404)."""


class UnknownWorkflow(Exception):
    """Workflowtypen findes ikke for sagssystemet (giver 400)."""


class StartFormInvalid(Exception):
    """Startformularens data er ugyldige (giver 422 med RJSF-``extraErrors``)."""

    def __init__(self, extra_errors: dict):
        super().__init__("Invalid start form data")
        self.extra_errors = extra_errors


def _filter_to_schema(schema: dict, data: dict) -> dict:
    """Kun felter, der står i skemaets ``properties`` (Spiff fanger ikke ekstra felter)."""
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return {}
    return {key: value for key, value in data.items() if key in properties}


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
        """EXISTS: en af brugerens principaler står på sagen. En deltager på en enkelt kørsel
        ser kørslen (``GET /runs/{id}``), men ikke sagen."""
        return self.access.case_access_clause(az_ident, Case.case_system, Case.case_id)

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
            navn=case.navn,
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
            if not self.access.has_case_access(az_ident, case_system, case_id):
                raise CaseAccessDenied()
            if case.navn is None:
                self._fill_name(case, system)
            return case

        # Ukendt sag: hent principaler og sagsdata fra sagssystemet. Har brugeren ikke
        # adgang, gemmes intet.
        try:
            principals = system.client.get_principals(case_id)
            data = system.client.get_case(case_id)
        except CaseNotFound as e:
            raise CaseAccessDenied() from e
        if not self._covers(az_ident, principals):
            raise CaseAccessDenied()
        self.access.replace_case_principals(
            case_system, case_id, principals.users, principals.groups
        )
        return self._create_case(
            case_system, case_id, data.case_number, data.enhed, az_ident, navn=data.navn
        )

    def _fill_name(self, case: Case, system: CaseSystem) -> None:
        """Hent navnet på en sag, der er oprettet uden. Fejler sagssystemet, prøves igen
        ved næste åbning."""
        try:
            data = system.client.get_case(case.case_id)
        except (CaseNotFound, CaseSystemError) as e:
            logger.warning("Case name not fetched: %s", type(e).__name__)
            return
        if data.navn:
            case.navn = data.navn
            self.db.add(case)
            self.db.commit()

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
        navn: str | None = None,
    ) -> Case:
        """Opret sagen. Vinder en samtidig forespørgsel, bruges dens række (unikt indeks)."""
        case = Case(
            case_system=case_system,
            case_id=case_id,
            case_number=case_number,
            enhed=enhed,
            navn=navn,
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

    def workflows(self, case_system: str, case_id: str, az_ident: str) -> list[WorkflowTypePublic]:
        """Workflowtyper, brugeren kan starte på sagen. Tom uden adgang til selve sagen."""
        if not self.access.has_case_access(az_ident, case_system, case_id):
            return []
        rows = self.db.exec(
            select(WorkflowType)
            .join(Process, Process.id == WorkflowType.process_id)
            .where(WorkflowType.case_system == case_system, Process.deleted_at.is_(None))
            .order_by(WorkflowType.label)
        ).all()
        return [WorkflowTypePublic.model_validate(row) for row in rows]

    # --- Startformular --------------------------------------------------------------------

    def _workflow_on_case(
        self, case_system: str, case_id: str, workflow_key: str, az_ident: str
    ) -> tuple[Case, WorkflowType]:
        """Sagen (principaler hentet igen) og workflowtypen, når brugeren må starte den.

        Det kræver adgang til selve sagen. En deltager på én kørsel kan se sagssiden, men
        arver ikke adgang til nye kørsler og kan derfor ikke starte dem.

        Raises:
            CaseAccessDenied: Sagen er ukendt, eller brugeren har ikke sagsadgang
            UnknownWorkflow: Workflowtypen findes ikke for sagssystemet
        """
        case = self._find_case(case_system, case_id)
        if case is None:
            raise CaseAccessDenied()
        self.sync_principals(case)
        if not self.access.has_case_access(az_ident, case_system, case_id):
            raise CaseAccessDenied()
        workflow = self.db.get(WorkflowType, workflow_key)
        if workflow is None or workflow.case_system != case_system:
            raise UnknownWorkflow(workflow_key)
        return case, workflow

    @staticmethod
    def workflow_start_form(
        workflow: WorkflowType, spiff: SpiffClient
    ) -> form_cache.CachedForm | None:
        """Startformularen på workflowtypens message start event (cachet pr. besked).

        Raises:
            SpiffError: Spiff fejlede
        """
        if not workflow.spiff_message_name:
            return None
        found, form = form_cache.get_start_form(workflow.spiff_message_name)
        if found:
            return form
        raw = spiff.start_form(workflow.spiff_message_name)
        form = (
            form_cache.CachedForm(
                raw["form_schema"].get("title"), raw["form_schema"], raw["form_ui_schema"]
            )
            if raw
            else None
        )
        form_cache.put_start_form(workflow.spiff_message_name, form)
        return form

    def start_form(
        self,
        case_system: str,
        case_id: str,
        workflow_key: str,
        az_ident: str,
        spiff: SpiffClient,
    ) -> form_cache.CachedForm | None:
        """Startformularen for workflowtypen på sagen, eller None.

        Raises:
            CaseAccessDenied, UnknownWorkflow, SpiffError
        """
        _, workflow = self._workflow_on_case(case_system, case_id, workflow_key, az_ident)
        return self.workflow_start_form(workflow, spiff)

    @staticmethod
    def _assignments(
        process: Process, form_data: dict
    ) -> list[tuple[ProcessStep, PrincipalType, str]]:
        """(step, principaltype, principal) for steps, der tildeles fra startformularen.

        ``meta.assign_from_start_field`` er et felt med et az-ident. Er det tomt, tildeles
        steppet ikke. ``meta.assign_group_from_start_field`` er et felt med id'et på en
        sikkerhedsgruppe i SBSYS. Det skal være udfyldt, for uden tildeling kan alle, der
        ser kørslen, løse steppet.

        Raises:
            StartFormInvalid: Et az-ident er ugyldigt, eller en gruppe mangler
        """
        result = []
        errors: dict[str, Any] = {}
        for step in process.steps:
            if step.deleted_at is not None:
                continue
            group_field = (step.meta or {}).get("assign_group_from_start_field")
            if group_field:
                try:
                    group = normalize_group_key(form_data.get(group_field))
                except ValueError:
                    message = f'Gruppen til steppet "{step.name}" mangler i startformularen.'
                    errors.setdefault("__errors", []).append(message)
                else:
                    result.append((step, PrincipalType.GROUP, group))
            field = (step.meta or {}).get("assign_from_start_field")
            if not field:
                continue
            value = form_data.get(field)
            if value in (None, ""):
                continue
            try:
                result.append((step, PrincipalType.USER, normalize_az_ident(str(value))))
            except ValueError:
                errors[field] = {"__errors": ["Skriv et gyldigt az-ident, fx az12345"]}
        if errors:
            raise StartFormInvalid(errors)
        return result

    @staticmethod
    def _due_dates(process: Process, form_data: dict) -> dict[int, date]:
        """Tidsfrist pr. step fra datofeltet i ``meta.due_from_start_field``. Et tomt felt
        giver ingen frist.

        Raises:
            StartFormInvalid: En dato er ugyldig
        """
        result: dict[int, date] = {}
        errors: dict[str, Any] = {}
        for step in process.steps:
            field = (step.meta or {}).get("due_from_start_field")
            if step.deleted_at is not None or not field or form_data.get(field) in (None, ""):
                continue
            try:
                result[step.id] = date.fromisoformat(str(form_data[field]))
            except ValueError:
                errors[field] = {"__errors": ["Angiv en gyldig dato."]}
        if errors:
            raise StartFormInvalid(errors)
        return result

    def _check_documents(self, case: Case, form: form_cache.CachedForm, data: dict) -> None:
        """Felter med ``ui:widget: sbsys-documents``: et påkrævet felt skal have mindst ét
        dokument, og alle valgte dokumenter skal ligge på sagen. Kravet om mindst ét står her og
        ikke som ``minItems`` i skemaet, fordi RJSF fylder en liste op til ``minItems`` med tomme
        pladser.

        Raises:
            StartFormInvalid: Et påkrævet felt er tomt, et dokument findes ikke på sagen, eller
                listen kan ikke hentes
        """
        required = set((form.schema or {}).get("required") or [])
        names = [
            name
            for name, ui in (form.ui_schema or {}).items()
            if isinstance(ui, dict) and ui.get("ui:widget") == DOCUMENTS_WIDGET
        ]
        empty = {
            name: {"__errors": ["Vælg mindst ét dokument fra sagen."]}
            for name in names
            if name in required and not data.get(name)
        }
        if empty:
            raise StartFormInvalid(empty)
        fields = [name for name in names if data.get(name)]
        if not fields:
            return
        system = get_case_system(case.case_system, self.db)
        try:
            known = {d.id for d in system.client.list_documents(case.case_id)} if system else set()
        except (DocumentsUnavailable, CaseNotFound, CaseSystemError):
            known = set()
        errors = {
            name: {"__errors": ["Vælg dokumenter fra sagen."]}
            for name in fields
            if not isinstance(data[name], list) or not set(map(str, data[name])) <= known
        }
        if errors:
            raise StartFormInvalid(errors)

    def list_documents(self, case_system: str, case_id: str, az_ident: str) -> list:
        """Dokumenterne på sagen. Kræver adgang til selve sagen.

        Raises:
            CaseAccessDenied, DocumentsUnavailable, CaseSystemError
        """
        case = self._find_case(case_system, case_id)
        if case is None or not self.access.has_case_access(az_ident, case_system, case_id):
            raise CaseAccessDenied()
        system = get_case_system(case_system, self.db)
        if system is None:
            raise CaseAccessDenied()
        try:
            return system.client.list_documents(case_id)
        except CaseNotFound as e:
            raise CaseAccessDenied() from e

    # --- POST /cases/{case_system}/{case_id}/runs --------------------------------------------

    def start_run(
        self,
        case_system: str,
        case_id: str,
        workflow_key: str,
        az_ident: str,
        spiff: SpiffClient,
        form_data: dict | None = None,
    ) -> ProcessRun:
        """Start et workflow på sagen: kørsel, step-runs, deltagere og en Spiff-instans.

        Har workflowtypen en startformular, valideres ``form_data`` mod den før noget
        oprettes, og de gyldige felter sendes til Spiff som ``start``. Steps med
        ``meta.assign_from_start_field`` får feltets az-ident som deltager med ``act``,
        og steps med ``meta.assign_group_from_start_field`` får feltets sikkerhedsgruppe.
        Kørslen, step-runs og deltagere gemmes i samme transaktion som Spiff-kaldet;
        fejler Spiff, rulles alt tilbage. Bagefter afstemmes kørslen mod Spiff, og
        ``run_started`` skrives til udbakken.

        Raises:
            CaseAccessDenied: Sagen er ukendt, eller brugeren har ikke sagsadgang
            UnknownWorkflow: Workflowtypen findes ikke for sagssystemet
            StartFormInvalid: Startformularens data er ugyldige
            SpiffError: Spiff fejlede
        """
        case, workflow = self._workflow_on_case(case_system, case_id, workflow_key, az_ident)
        process = self.db.exec(
            select(Process)
            .where(Process.id == workflow.process_id, Process.deleted_at.is_(None))
            .options(selectinload(Process.steps))
        ).first()
        if process is None:
            raise UnknownWorkflow(workflow_key)

        start_data: dict | None = None
        form = self.workflow_start_form(workflow, spiff)
        if form is not None:
            submitted = form_data or {}
            errors = validate_form(form.schema, form.ui_schema, submitted, extensions=True)
            if errors:
                raise StartFormInvalid(to_error_schema(errors))
            start_data = _filter_to_schema(form.schema, submitted)
            self._check_documents(case, form, start_data)
        assignments = self._assignments(process, start_data or {})
        due_dates = self._due_dates(process, start_data or {})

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
                **({"navn": case.navn} if case.navn else {}),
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
                step_run = template._create_step_run_from_template(run.id, step)
                step_run.due_date = due_dates.get(step.id)
                self.db.add(step_run)
        for step, principal_type, principal in assignments:
            self.db.add(
                ProcessRunParticipant(
                    run_id=run.id,
                    principal_type=principal_type,
                    principal=principal,
                    step_id=step.id,
                    access=ParticipantAccess.ACT,
                    created_by=az_ident,
                )
            )
        self.db.flush()

        message = {
            "run_id": run.id,
            "case_system": case_system,
            "case_id": case_id,
            "case_number": case.case_number,
            "enhed": case.enhed,
            "started_by": az_ident,
            "servicekonto": settings.SPIFF_SERVICE_ACCOUNT,
        }
        if settings.WORKFLOW_APP_URL:
            message["workflow_url"] = settings.WORKFLOW_APP_URL.rstrip("/")
        if start_data is not None:
            message["start"] = start_data
        try:
            instance_id = spiff.start_instance(
                workflow.spiff_model, message, message_name=workflow.spiff_message_name
            )
        except Exception:
            self.db.rollback()
            raise
        run.spiff_instance_id = instance_id
        self.db.add(run)
        self.db.commit()
        run_id = run.id
        # Status kommer fra Spiff: afstem straks, så første opgave vises med det samme
        # (hændelser fra Spiff under starten kan ikke kobles, før kørslen er gemt).
        reconcile_quietly(self.db, spiff, run_id)
        run = self.db.get(ProcessRun, run_id)
        if notifications.enqueue_run_started(self.db, run):
            self.db.commit()
        self.db.refresh(run)
        return run
