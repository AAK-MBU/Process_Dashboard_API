"""Handlinger på steps i API v2 (kontraktens afsnit 6).

Et step kobles til en Spiff-task via ``process_step.meta.spiff_task_spec`` (BPMN-id'et
på tasken). Regler for ``action_element``:

- ``action_required`` og en klar (READY) menneskelig Spiff-task med samme BPMN-id →
  handlingen "Åbn opgave" (``open_task``, forventer en ``view``).
- ``failed`` med ``can_rerun`` (og genstarter tilbage) → "Genstart step" (``rerun``,
  sekundær, forventer ``close``).
- ellers et element med titel og beskrivelse uden handlinger, eller ``null``.

Afsendelse af en task:

1. Formulardata valideres i API'et (``app/validation/forms.py``) mod det skema, Spiff gav,
   da tasken blev åbnet (``form_cache``; hentes igen fra Spiff, hvis det mangler). Er data
   ugyldige, vises formularen igen med ``extraErrors``, og Spiff kaldes ikke.
2. Gyldige data sendes til Spiff. Afviser Spiff dem alligevel
   (``task_data_validation_error``), vises Spiffs tekst øverst i formularen, og der logges
   en advarsel, fordi de to valideringer er uenige.
3. Fejler procesinstansen (fejlsvar fra Spiff eller status ``error`` bagefter), markeres
   steppet som fejlet med Spiffs fejltekst.

**Midlertidig statussynkronisering:** Ellers sætter API'et selv steppet til fuldført og
næste step med en ``spiff_task_spec`` til ``action_required``. Hvordan status skal gå fra
Spiff til API'et, er ikke besluttet; indtil da er dette den eneste kobling.
"""

import logging
from collections.abc import Sequence
from typing import Any

import anyio.from_thread
from sqlmodel import Session, select

from app.core.action_ref import ActionKind, ActionRef, sign_action_ref
from app.integrations.spiff import (
    SpiffClient,
    SpiffError,
    SpiffTask,
    SpiffTaskError,
    SpiffValidationError,
)
from app.models import ProcessRun, ProcessStepRun, StepRunStatus, WorkflowType
from app.models.v2 import (
    Action,
    ActionElement,
    ActionError,
    ActionView,
    CloseResponse,
    ViewResponse,
)
from app.services import form_cache
from app.services.access_service import RunAccessService
from app.services.outcome import outcome_from_form
from app.services.rerun_service import StepRerunError, rerun_step_run
from app.services.v2_runs import live_steps, step_meta
from app.validation.forms import to_error_schema, validate_form

logger = logging.getLogger(__name__)


class ActionNotFound(Exception):
    """Kørslen eller steppet findes ikke (længere) eller er ikke synligt (giver 404)."""


class ActionRejected(Exception):
    """Handlingen kan ikke udføres i stepets nuværende tilstand (giver 409)."""


def filter_form_data(schema: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    """Kun de nøgler fra task-data, der er felter i formularskemaets ``properties``."""
    properties = schema.get("properties") if isinstance(schema, dict) else None
    if not isinstance(properties, dict):
        return {}
    return {key: value for key, value in (data or {}).items() if key in properties}


def error_schema(errors: dict[str, list[str]]) -> dict[str, Any]:
    """Felt → fejltekster som RJSF's ErrorSchema: ``{"felt": {"__errors": [...]}}``.

    Feltnavne med punktum (``adresse.postnr``) bliver indlejrede objekter; fejl uden
    felt lægges på roden.
    """
    result: dict[str, Any] = {}
    for field, messages in errors.items():
        node = result
        if field:
            for part in field.split("."):
                node = node.setdefault(part, {})
        node.setdefault("__errors", []).extend(messages)
    return result


class ActionService:
    """Bygger handlinger til steps og udfører dem."""

    def __init__(self, db: Session, spiff: SpiffClient):
        self.db = db
        self.spiff = spiff
        self.access = RunAccessService(db)

    # --- Opslag --------------------------------------------------------------------

    def spiff_model_for(self, run: ProcessRun) -> str | None:
        """Spiff-modellen for kørslens proces (fra ``workflow_type``)."""
        if run.process_id is None:
            return None
        statement = select(WorkflowType.spiff_model).where(
            WorkflowType.process_id == run.process_id
        )
        if run.case_system:
            statement = statement.where(WorkflowType.case_system == run.case_system)
        return self.db.exec(statement).first()

    def _ready_tasks(self, run: ProcessRun) -> list[SpiffTask]:
        model = self.spiff_model_for(run)
        if not model or not run.spiff_instance_id:
            return []
        return self.spiff.list_ready_tasks(model, run.spiff_instance_id)

    # --- action_element pr. step ------------------------------------------------------

    def action_elements(
        self, runs: Sequence[ProcessRun], az_ident: str
    ) -> dict[int, ActionElement | None]:
        """``action_element`` pr. step-run-id for kørslerne. Spiff kaldes kun for kørsler
        med et ventende step, der er koblet til en Spiff-task."""
        result: dict[int, ActionElement | None] = {}
        for run in runs:
            steps = live_steps(run)
            needs_spiff = any(
                s.status == StepRunStatus.ACTION_REQUIRED and step_meta(s).get("spiff_task_spec")
                for s in steps
            )
            tasks: list[SpiffTask] = []
            spiff_error: str | None = None
            if needs_spiff:
                try:
                    tasks = self._ready_tasks(run)
                except SpiffError as e:
                    logger.warning("Spiff ready tasks for run %s failed: %s", run.id, e)
                    spiff_error = "Opgavesystemet svarer ikke. Prøv igen senere."
            for step in steps:
                result[step.id] = self._element(run, step, tasks, spiff_error, az_ident)
        return result

    def _element(
        self,
        run: ProcessRun,
        step: ProcessStepRun,
        tasks: list[SpiffTask],
        spiff_error: str | None,
        az_ident: str,
    ) -> ActionElement | None:
        name = step.step.name if step.step else f"Step {step.step_index}"
        if step.status == StepRunStatus.ACTION_REQUIRED:
            spec = step_meta(step).get("spiff_task_spec")
            task = next((t for t in tasks if spec and t.task_spec == spec), None)
            if task and not self.access.may_act_on_step(az_ident, run.id, step.step_id):
                return ActionElement(
                    title=task.title or name, description="Opgaven er tildelt en anden."
                )
            if task:
                ref = sign_action_ref(
                    ActionRef(run.id, step.id, ActionKind.OPEN_TASK, az_ident, task.guid)
                )
                return ActionElement(
                    title=task.title or name,
                    description="Opgaven venter på at blive udført.",
                    actions=[Action(ref=ref, label="Åbn opgave", style="primary", expects="view")],
                )
            error = (
                ActionError(type="task_system_unavailable", description=spiff_error)
                if spiff_error
                else None
            )
            return ActionElement(
                title=name, description="Steppet venter på en handling.", error=error
            )
        if step.status == StepRunStatus.FAILED:
            failure = step.failure or {}
            message = str(failure.get("message") or failure.get("error") or "Steppet fejlede.")
            actions = []
            if step.can_rerun and step.rerun_count < step.max_reruns:
                ref = sign_action_ref(ActionRef(run.id, step.id, ActionKind.RERUN, az_ident))
                actions.append(
                    Action(ref=ref, label="Genstart step", style="secondary", expects="close")
                )
            return ActionElement(
                title=name,
                description=message,
                actions=actions,
                error=ActionError(type="step_failed", description=message),
            )
        return None

    # --- Udførelse ------------------------------------------------------------------

    def _step_run(self, ref: ActionRef) -> tuple[ProcessRun, ProcessStepRun]:
        step_run = self.db.get(ProcessStepRun, ref.step_run_id)
        run = self.db.get(ProcessRun, ref.run_id)
        if (
            not step_run
            or not run
            or step_run.deleted_at is not None
            or step_run.run_id != run.id
            or run.deleted_at is not None
        ):
            raise ActionNotFound()
        return run, step_run

    def execute(self, ref: ActionRef, form_data: dict[str, Any]) -> ViewResponse | CloseResponse:
        """Udfør handlingen. Synligheden er tjekket af kalderen.

        Raises:
            ActionNotFound: Kørslen/steppet findes ikke
            ActionRejected: Steppet er ikke (længere) i en tilstand, hvor handlingen giver mening
            SpiffError: Spiff fejlede (giver 502)
        """
        run, step_run = self._step_run(ref)
        if ref.kind in (ActionKind.OPEN_TASK, ActionKind.SUBMIT_TASK) and not (
            self.access.may_act_on_step(ref.sub, run.id, step_run.step_id)
        ):
            raise ActionRejected("Opgaven er tildelt en anden.")
        if ref.kind == ActionKind.OPEN_TASK:
            return self._open_task(run, step_run, ref)
        if ref.kind == ActionKind.SUBMIT_TASK:
            return self._submit_task(run, step_run, ref, form_data)
        return self._rerun(step_run)

    def _require_open(self, run: ProcessRun, step_run: ProcessStepRun) -> None:
        if step_run.status != StepRunStatus.ACTION_REQUIRED or not run.spiff_instance_id:
            raise ActionRejected(
                "Opgaven er allerede løst eller venter ikke længere. Genindlæs siden."
            )

    def _view(
        self,
        run: ProcessRun,
        step_run: ProcessStepRun,
        task_guid: str,
        form: form_cache.CachedForm,
        form_data: dict[str, Any],
        az_ident: str,
        extra_errors: dict[str, Any] | None = None,
    ) -> ViewResponse:
        submit_ref = sign_action_ref(
            ActionRef(run.id, step_run.id, ActionKind.SUBMIT_TASK, az_ident, task_guid)
        )
        subtitle_parts = [
            run.process.name if run.process else None,
            (run.meta or {}).get("case_number"),
        ]
        return ViewResponse(
            view=ActionView(
                title=form.title or (step_run.step.name if step_run.step else "Opgave"),
                subtitle=" · ".join(p for p in subtitle_parts if p) or None,
                schema=form.schema,
                uiSchema=form.ui_schema,
                formData=form_data,
                extraErrors=extra_errors,
                actions=[Action(ref=submit_ref, label="Send", style="primary", expects="close")],
            )
        )

    def _fetch_form(self, run: ProcessRun, step_run: ProcessStepRun, task_guid: str):
        """Hent tasken fra Spiff og gem dens skema på serveren."""
        task: SpiffTask = self.spiff.get_task(run.spiff_instance_id, task_guid)
        form = form_cache.CachedForm(task.title, task.form_schema, task.form_ui_schema)
        form_cache.put(run.id, step_run.id, task_guid, form)
        return task, form

    def _open_task(self, run: ProcessRun, step_run: ProcessStepRun, ref: ActionRef) -> ViewResponse:
        self._require_open(run, step_run)
        task, form = self._fetch_form(run, step_run, ref.task_guid)
        form_data = filter_form_data(task.form_schema, task.data)
        return self._view(run, step_run, ref.task_guid, form, form_data, ref.sub)

    def _submit_task(
        self,
        run: ProcessRun,
        step_run: ProcessStepRun,
        ref: ActionRef,
        form_data: dict[str, Any],
    ) -> ViewResponse | CloseResponse:
        self._require_open(run, step_run)
        form = form_cache.get(run.id, step_run.id, ref.task_guid)
        if form is None:
            _, form = self._fetch_form(run, step_run, ref.task_guid)
        errors = validate_form(form.schema, form.ui_schema, form_data, extensions=True)
        if errors:
            return self._view(
                run, step_run, ref.task_guid, form, form_data, ref.sub, to_error_schema(errors)
            )
        outcome = outcome_from_form(form.schema, form.ui_schema, form_data, ref.sub)
        try:
            self.spiff.put_task(run.spiff_instance_id, ref.task_guid, form_data)
        except SpiffValidationError as e:
            logger.warning(
                "Validators disagree: Spiff rejected task data the API accepted "
                "(run %s, step run %s): %s",
                run.id,
                step_run.id,
                e.message,
            )
            return self._view(
                run, step_run, ref.task_guid, form, form_data, ref.sub, error_schema(e.errors)
            )
        except SpiffTaskError as e:
            if self._instance_status(run) == "error":
                step_run.outcome = outcome
                self._mark_failed(run, step_run, e.message, ref.sub)
                return CloseResponse(
                    message=f"Opgaven blev sendt, men workflowet fejlede: {e.message}"
                )
            raise
        step_run.outcome = outcome
        instance_status = self._instance_status(run)
        if instance_status == "error":
            message = "Workflowet fejlede i Spiff efter afsendelsen."
            self._mark_failed(run, step_run, message, ref.sub)
            return CloseResponse(message=f"Opgaven blev sendt, men workflowet fejlede: {message}")
        self.advance_after_task(
            run, step_run, ref.sub, instance_complete=instance_status == "complete"
        )
        return CloseResponse(message="Opgaven er sendt.")

    def _instance_status(self, run: ProcessRun) -> str | None:
        """Procesinstansens status, eller None hvis den ikke kan læses."""
        model = self.spiff_model_for(run)
        if not model or not run.spiff_instance_id:
            return None
        try:
            return self.spiff.instance_status(model, run.spiff_instance_id)
        except SpiffError as e:
            logger.warning("Could not read Spiff instance status for run %s: %s", run.id, e)
            return None

    def _mark_failed(
        self, run: ProcessRun, step_run: ProcessStepRun, message: str, az_ident: str
    ) -> None:
        """Steppet fejlede, fordi procesinstansen i Spiff fejlede."""
        step_run.status = StepRunStatus.FAILED
        step_run.failure = {"error": "spiff_instance_error", "message": message}
        step_run.last_modified_by = az_ident
        self.db.add(step_run)
        self.db.commit()

    def advance_after_task(
        self,
        run: ProcessRun,
        step_run: ProcessStepRun,
        az_ident: str,
        *,
        instance_complete: bool = False,
    ) -> None:
        """Midlertidig statussynkronisering: steppet er fuldført, og næste step med en
        Spiff-task venter på en handling. Er procesinstansen færdig (fx en afvisning, der
        afslutter flowet), springes de resterende Spiff-steps over (``optional``/"skipped").
        Kørslens status
        følger via commit-eventet."""
        step_run.status = StepRunStatus.SUCCESS
        step_run.last_modified_by = az_ident
        self.db.add(step_run)
        later = [
            s
            for s in live_steps(run)
            if (s.step_index or 0) > (step_run.step_index or 0)
            and s.status == StepRunStatus.PENDING
        ]
        if instance_complete:
            # Spiff-tasks, der aldrig kommer; andre steps (fx fra robotter) røres ikke.
            for s in later:
                if step_meta(s).get("spiff_task_spec"):
                    s.status = StepRunStatus.OPTIONAL
                    self.db.add(s)
            self.db.commit()
            return
        nxt = next((s for s in later if step_meta(s).get("spiff_task_spec")), None)
        if nxt is not None:
            nxt.status = StepRunStatus.ACTION_REQUIRED
            self.db.add(nxt)
        self.db.commit()

    def _rerun(self, step_run: ProcessStepRun) -> CloseResponse:
        try:
            result = anyio.from_thread.run(rerun_step_run, self.db, step_run.id)
        except StepRerunError as e:
            if e.status_code == 404:
                raise ActionNotFound() from e
            raise ActionRejected(e.detail) from e
        outcome = result["rerun_result"]
        if outcome.get("result") == "success":
            return CloseResponse(message="Steppet er sat til genstart.")
        return CloseResponse(message=f"Genstart mislykkedes: {outcome.get('message') or ''}")
