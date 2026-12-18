"""Handlinger på steps i API v2 (kontraktens afsnit 6).

Et step-run står for én Spiff-task (``process_step_run.spiff_task_guid``), som lytteren
til Spiffs event stream eller afstemningen har sat (``app/services/step_status.py``).
Regler for ``action_element``:

- ``action_required`` med en Spiff-task → handlingen "Åbn opgave" (``open_task``,
  forventer en ``view``). Lister kalder ikke Spiff; tasken tjekkes, når den åbnes.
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
3. Udfaldet gemmes på step-runnet, og kørslen afstemmes straks mod Spiffs ``task-info``
   (``spiff_sync.reconcile_run``), så næste opgave vises med det samme. Status kommer
   altid fra Spiff, også når procesinstansen fejler.
"""

import logging
from collections.abc import Sequence
from typing import Any

import anyio.from_thread
from sqlmodel import Session

from app.core.action_ref import ActionKind, ActionRef, sign_action_ref
from app.integrations.spiff import (
    SpiffClient,
    SpiffError,
    SpiffTask,
    SpiffTaskError,
    SpiffValidationError,
)
from app.models import ProcessRun, ProcessStepRun, StepRunStatus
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
from app.services.spiff_sync import reconcile_quietly
from app.services.step_status import spiff_model_for
from app.services.v2_runs import live_steps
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
        return spiff_model_for(self.db, run)

    # --- action_element pr. step ------------------------------------------------------

    def action_elements(
        self, runs: Sequence[ProcessRun], az_ident: str
    ) -> dict[int, ActionElement | None]:
        """``action_element`` pr. step-run-id for kørslerne. Spiff kaldes ikke."""
        result: dict[int, ActionElement | None] = {}
        for run in runs:
            for step in live_steps(run):
                result[step.id] = self._element(run, step, az_ident)
        return result

    def _element(
        self, run: ProcessRun, step: ProcessStepRun, az_ident: str
    ) -> ActionElement | None:
        name = step.step.name if step.step else f"Step {step.step_index}"
        if step.status == StepRunStatus.ACTION_REQUIRED:
            if step.spiff_task_guid and run.spiff_instance_id:
                if not self.access.may_act_on_step(az_ident, run.id, step.step_id):
                    return ActionElement(title=name, description="Opgaven er tildelt en anden.")
                ref = sign_action_ref(
                    ActionRef(run.id, step.id, ActionKind.OPEN_TASK, az_ident, step.spiff_task_guid)
                )
                return ActionElement(
                    title=name,
                    description="Opgaven venter på at blive udført.",
                    actions=[Action(ref=ref, label="Åbn opgave", style="primary", expects="view")],
                )
            return ActionElement(title=name, description="Steppet venter på en handling.")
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

    _GONE = "Opgaven er allerede løst eller venter ikke længere. Genindlæs siden."

    def _require_open(self, run: ProcessRun, step_run: ProcessStepRun, ref: ActionRef) -> None:
        if (
            step_run.status != StepRunStatus.ACTION_REQUIRED
            or not run.spiff_instance_id
            or step_run.spiff_task_guid != ref.task_guid
        ):
            raise ActionRejected(self._GONE)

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
        self._require_open(run, step_run, ref)
        task, form = self._fetch_form(run, step_run, ref.task_guid)
        if (task.state or "READY").upper() != "READY":
            # Spiff er nået videre, end databasen viser: afstem, og bed om genindlæsning.
            reconcile_quietly(self.db, self.spiff, run.id)
            raise ActionRejected(self._GONE)
        form_data = filter_form_data(task.form_schema, task.data)
        return self._view(run, step_run, ref.task_guid, form, form_data, ref.sub)

    def _submit_task(
        self,
        run: ProcessRun,
        step_run: ProcessStepRun,
        ref: ActionRef,
        form_data: dict[str, Any],
    ) -> ViewResponse | CloseResponse:
        self._require_open(run, step_run, ref)
        form = form_cache.get(run.id, step_run.id, ref.task_guid)
        if form is None:
            _, form = self._fetch_form(run, step_run, ref.task_guid)
        errors = validate_form(form.schema, form.ui_schema, form_data, extensions=True)
        if errors:
            return self._view(
                run, step_run, ref.task_guid, form, form_data, ref.sub, to_error_schema(errors)
            )
        outcome = outcome_from_form(form.schema, form.ui_schema, form_data, ref.sub)
        run_id, step_run_id = run.id, step_run.id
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
                reconcile_quietly(
                    self.db,
                    self.spiff,
                    run_id,
                    submitted=(step_run_id, outcome, ref.sub),
                    error_message=e.message,
                )
                return CloseResponse(
                    message=f"Opgaven blev sendt, men workflowet fejlede: {e.message}"
                )
            raise
        instance_status = self._instance_status(run)
        reconcile_quietly(self.db, self.spiff, run_id, submitted=(step_run_id, outcome, ref.sub))
        if instance_status == "error":
            message = "Workflowet fejlede i Spiff efter afsendelsen."
            return CloseResponse(message=f"Opgaven blev sendt, men workflowet fejlede: {message}")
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
