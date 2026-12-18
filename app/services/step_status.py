"""Step-status fra Spiff: én idempotent indgang for lytteren og afstemningen.

Kobling:

- Kørslen findes via ``process_run.spiff_instance_id`` = hændelsens
  ``process_instance_id``.
- Steppet findes via ``process_step.meta.spiff_task_spec`` = hændelsens ``task_spec``
  (BPMN-id'et; delopgaver i en multi-instance hedder ``<id> [child]`` og hører til samme
  step).
- Step-runnet findes via ``process_step_run.spiff_task_guid`` = hændelsens ``task_id``.
  Én ``task_id`` er ét step-run: en ny ``task_id`` for et step tager stepets tomme
  step-run (oprettet ved start), eller et nyt step-run oprettes (fx når flowet vender
  tilbage til samme step, så historikken bevares). En kendt ``task_id``, der bliver klar
  igen (genforsøg efter fejl), bruger samme step-run og tæller ``rerun_count`` op.

Rækkefølge: step-runnet gemmer Spiffs ``last_state_change`` for den tilstand, det viser
(``spiff_last_state_change``, fra hændelsen eller ``task-info``). En tilstand med et ældre
tidspunkt ignoreres, så en sent leveret hændelse ikke ruller en nyere status tilbage.

Mapping fra Spiffs task-tilstand:

- ``READY`` → ``action_required`` for menneskelige tasks (``UserTask``/``ManualTask``),
  ellers ``running`` (script- og servicetasks). Kun ``action_required`` udløser
  ``step_ready``.
- ``COMPLETED`` → ``success`` (v2: ``completed``).
- ``ERROR`` → ``failed``.
- ``CANCELLED`` → ``cancelled`` (kun for en task, der allerede har et step-run).
- ``FUTURE``, ``WAITING`` og øvrige tilstande ændrer intet.

En ``ERROR`` på en task uden step (fx en scripttask, der ikke vises) markerer det senest
fuldførte step-run med en Spiff-task som fejlet, med taskens id i ``failure``. Bliver den
task klar eller fuldført igen, sættes step-runnet tilbage til ``success``.

Kørslen afsluttes på ``spiff.workflow`` med ``Workflow completed`` (resterende Spiff-steps
uden task bliver ``optional``/"skipped", og ``run_completed`` udløses) eller ``Workflow
cancelled`` (kørslen bliver ``cancelled``). Underprocessers workflow-hændelser (med
``parent_task_id``) ignoreres.

``STATUS_LOCK`` serialiserer statusændringer i processen, så lytteren og afstemningen ikke
skriver samtidig. Lytteren forudsætter derfor én proces (én uvicorn-worker).
"""

import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sqlmodel import Session, select

from app.models import (
    NotificationEvent,
    ProcessRun,
    ProcessStep,
    ProcessStepRun,
    SpiffEvent,
    StepRunStatus,
    WorkflowType,
)
from app.models.enums import ProcessRunStatus
from app.services import notifications

logger = logging.getLogger(__name__)

STATUS_LOCK = threading.RLock()

HUMAN_TASK_TYPES = {"UserTask", "ManualTask", "User Task", "Manual Task"}
_CHILD_SUFFIX = " [child]"
_HANDLED_STATES = {"READY", "COMPLETED", "ERROR", "CANCELLED"}
ERROR_FROM_OTHER_TASK = "spiff_task_error"


def normalize_task_spec(task_spec: str | None) -> str | None:
    """BPMN-id'et uden multi-instance-endelsen ``[child]``."""
    if not task_spec:
        return None
    spec = str(task_spec)
    return spec[: -len(_CHILD_SUFFIX)] if spec.endswith(_CHILD_SUFFIX) else spec


def spiff_model_for(db: Session, run: ProcessRun) -> str | None:
    """Spiff-modellen for kørslens proces (fra ``workflow_type``)."""
    if run.process_id is None:
        return None
    statement = select(WorkflowType.spiff_model).where(WorkflowType.process_id == run.process_id)
    if run.case_system:
        statement = statement.where(WorkflowType.case_system == run.case_system)
    return db.exec(statement).first()


@dataclass(frozen=True)
class TaskState:
    """En Spiff-tasks tilstand, fra en hændelse eller fra ``task-info``."""

    task_id: str
    task_spec: str | None
    task_type: str | None
    state: str
    message: str | None = None
    last_state_change: float | None = None  # Spiffs tidspunkt for tilstandsskiftet (epoch)


class StepStatusService:
    """Sætter step- og kørselsstatus ud fra Spiff. Kalderen committer.

    Servicen holder på de kørsler, den har ændret, til den slettes. Commit-eventet
    beregner kørslens status ud fra de step-runs, der ligger i sessionen, og sessionen
    holder kun svage referencer til uændrede objekter; derfor skal servicen leve, til
    kalderen har committet.
    """

    def __init__(self, db: Session):
        self.db = db
        self.runs: list[ProcessRun] = []

    # --- Opslag ------------------------------------------------------------------------

    def run_for_instance(self, instance_id: Any) -> ProcessRun | None:
        if instance_id in (None, ""):
            return None
        run = self.db.exec(
            select(ProcessRun).where(
                ProcessRun.spiff_instance_id == str(instance_id),
                ProcessRun.deleted_at.is_(None),
            )
        ).first()
        if run is not None:
            self.keep(run)
        return run

    def keep(self, run: ProcessRun) -> None:
        """Hold kørslen og alle dens step-runs i live til commit (se klassens docstring)."""
        if run not in self.runs:
            _ = list(run.steps)
            self.runs.append(run)

    def _steps_by_spec(self, process_id: int | None) -> dict[str, ProcessStep]:
        if process_id is None:
            return {}
        steps = self.db.exec(
            select(ProcessStep).where(
                ProcessStep.process_id == process_id, ProcessStep.deleted_at.is_(None)
            )
        ).all()
        result = {}
        for step in steps:
            spec = (step.meta or {}).get("spiff_task_spec")
            if spec:
                result[str(spec)] = step
        return result

    @staticmethod
    def _step_runs(run: ProcessRun) -> list[ProcessStepRun]:
        """Alle kørslens step-runs. De indlæses alle, så commit-eventet beregner kørslens
        status ud fra hele kørslen."""
        return [s for s in run.steps if s.deleted_at is None]

    def _new_step_run(self, run: ProcessRun, step: ProcessStep, siblings: list) -> ProcessStepRun:
        """Et nyt step-run for steppet, som skabelonen ved start, med søskendes frist."""
        step_run = ProcessStepRun(
            run_id=run.id,
            step_id=step.id,
            step_index=step.index,
            can_rerun=step.is_rerunnable,
            rerun_config=dict(step.rerun_config or {}) if step.is_rerunnable else {},
            max_reruns=(step.rerun_config or {}).get("max_retries", 3) if step.is_rerunnable else 0,
            due_date=next((s.due_date for s in reversed(siblings) if s.due_date), None),
        )
        self.db.add(step_run)
        run.steps.append(step_run)
        return step_run

    def _step_run_for(
        self, run: ProcessRun, step: ProcessStep, task_id: str, create: bool
    ) -> ProcessStepRun | None:
        step_runs = self._step_runs(run)
        known = next((s for s in step_runs if s.spiff_task_guid == task_id), None)
        if known is not None or not create:
            return known
        siblings = sorted((s for s in step_runs if s.step_id == step.id), key=lambda s: s.id or 0)
        empty = next(
            (
                s
                for s in siblings
                if s.spiff_task_guid is None and s.status == StepRunStatus.PENDING
            ),
            None,
        )
        step_run = empty or self._new_step_run(run, step, siblings)
        step_run.spiff_task_guid = task_id
        self.db.add(step_run)
        self.db.flush()
        return step_run

    # --- Statusfunktioner -------------------------------------------------------------

    def mark_ready(self, run: ProcessRun, step_run: ProcessStepRun, human: bool = True) -> bool:
        """Steppet venter: ``action_required`` (person) eller ``running`` (automatisk).

        Idempotent: står steppet allerede sådan, ændres intet, og der skrives ingen
        besked. Ved ``action_required`` skrives ``step_ready`` til udbakken i samme
        transaktion.

        Returns:
            Om status blev ændret.
        """
        target = StepRunStatus.ACTION_REQUIRED if human else StepRunStatus.RUNNING
        if step_run.status == target:
            return False
        if step_run.status == StepRunStatus.FAILED:
            step_run.rerun_count = (step_run.rerun_count or 0) + 1
        step_run.status = target
        step_run.failure = None
        step_run.finished_at = None
        self.db.add(step_run)
        if target == StepRunStatus.ACTION_REQUIRED:
            notifications.enqueue_step_event(self.db, NotificationEvent.STEP_READY, run, step_run)
        return True

    def mark_completed(self, step_run: ProcessStepRun) -> bool:
        if step_run.status == StepRunStatus.SUCCESS:
            return False
        step_run.status = StepRunStatus.SUCCESS
        step_run.failure = None
        self.db.add(step_run)
        return True

    def mark_failed(self, step_run: ProcessStepRun, failure: dict[str, Any]) -> bool:
        if step_run.status == StepRunStatus.FAILED and step_run.failure == failure:
            return False
        step_run.status = StepRunStatus.FAILED
        step_run.failure = failure
        self.db.add(step_run)
        return True

    def mark_cancelled(self, step_run: ProcessStepRun) -> bool:
        if step_run.status == StepRunStatus.CANCELLED:
            return False
        step_run.status = StepRunStatus.CANCELLED
        self.db.add(step_run)
        return True

    # --- Task-tilstand -----------------------------------------------------------------

    def apply_task(self, run: ProcessRun, task: TaskState) -> bool:
        """Sæt status for den task, ``task`` beskriver. Idempotent.

        Returns:
            Om noget blev ændret.
        """
        state = (task.state or "").upper()
        if state not in _HANDLED_STATES or not task.task_id:
            return False
        self.keep(run)
        step = self._steps_by_spec(run.process_id).get(normalize_task_spec(task.task_spec) or "")
        if step is None:
            return self._apply_unmapped(run, task, state)
        step_run = self._step_run_for(run, step, task.task_id, create=state != "CANCELLED")
        if step_run is None:
            return False
        seen = step_run.spiff_last_state_change
        if task.last_state_change is not None:
            if seen is not None and task.last_state_change < seen:
                # Ældre end den tilstand, step-runnet allerede viser (fx en hændelse, der
                # kommer efter afstemningen).
                return False
            if seen != task.last_state_change:
                step_run.spiff_last_state_change = task.last_state_change
                self.db.add(step_run)
        if state == "READY":
            human = task.task_type is None or task.task_type in HUMAN_TASK_TYPES
            return self.mark_ready(run, step_run, human=human)
        if state == "COMPLETED":
            return self.mark_completed(step_run)
        if state == "ERROR":
            return self.mark_failed(
                step_run,
                {
                    "error": ERROR_FROM_OTHER_TASK,
                    "message": task.message or "Opgaven fejlede i Spiff.",
                    "task_spec": task.task_spec,
                    "task_id": task.task_id,
                },
            )
        return self.mark_cancelled(step_run)

    def _apply_unmapped(self, run: ProcessRun, task: TaskState, state: str) -> bool:
        """En task uden step: en fejl vises på det senest fuldførte Spiff-step."""
        step_runs = self._step_runs(run)
        blamed = [
            s
            for s in step_runs
            if (s.failure or {}).get("task_id") == task.task_id and s.status == StepRunStatus.FAILED
        ]
        if state in ("READY", "COMPLETED"):
            for step_run in blamed:
                step_run.status = StepRunStatus.SUCCESS
                step_run.failure = None
                self.db.add(step_run)
            return bool(blamed)
        if blamed or state != "ERROR":
            return False
        done = [s for s in step_runs if s.spiff_task_guid and s.status == StepRunStatus.SUCCESS]
        if not done:
            logger.warning(
                "Spiff task %s (%s) failed in run %s, but no step shows it",
                task.task_id,
                task.task_spec,
                run.id,
            )
            return False
        target = max(done, key=lambda s: (s.step_index or 0, s.id or 0))
        return self.mark_failed(
            target,
            {
                "error": ERROR_FROM_OTHER_TASK,
                "message": task.message or f"Workflowet fejlede i Spiff ({task.task_spec}).",
                "task_spec": task.task_spec,
                "task_id": task.task_id,
            },
        )

    def apply_tasks(self, run: ProcessRun, tasks: Iterable[TaskState]) -> int:
        """``apply_task`` for hver task i rækkefølge. Returns antal ændringer."""
        return sum(1 for task in tasks if self.apply_task(run, task))

    # --- Kørslen -----------------------------------------------------------------------

    def finish_run(self, run: ProcessRun, completed: bool) -> bool:
        """Spiff har afsluttet (``completed``) eller annulleret flowet.

        Spiff-steps uden task bliver ``optional`` ("skipped"); andre steps (fx fra
        robotter) røres ikke. Ved annullering bliver ventende Spiff-steps ``cancelled`` og
        kørslen ``cancelled``. Ved afslutning skrives ``run_completed`` til udbakken.

        Returns:
            Om noget blev ændret.
        """
        self.keep(run)
        specs = self._steps_by_spec(run.process_id)
        spiff_step_ids = {step.id for step in specs.values()}
        changed = False
        for step_run in self._step_runs(run):
            if step_run.step_id not in spiff_step_ids:
                continue
            if step_run.status == StepRunStatus.PENDING and step_run.spiff_task_guid is None:
                step_run.status = StepRunStatus.OPTIONAL
                self.db.add(step_run)
                changed = True
            elif not completed and step_run.status in (
                StepRunStatus.ACTION_REQUIRED,
                StepRunStatus.RUNNING,
            ):
                step_run.status = StepRunStatus.CANCELLED
                self.db.add(step_run)
                changed = True
        if not completed and run.status != ProcessRunStatus.CANCELLED:
            run.status = ProcessRunStatus.CANCELLED
            self.db.add(run)
            changed = True
        if completed:
            run.update_status_from_steps(self._step_runs(run))
            self.db.add(run)
            if run.status == ProcessRunStatus.COMPLETED:
                notifications.enqueue_run_completed(self.db, run)
        return changed

    # --- Hændelser ---------------------------------------------------------------------

    def apply_event(self, event: SpiffEvent) -> bool:
        """Behandl en gemt hændelse. Ukendte instanser og typer ignoreres.

        Returns:
            Om status blev ændret.
        """
        run = self.run_for_instance(event.process_instance_id)
        if run is None:
            return False
        data = event.data or {}
        if event.type == "spiff.task":
            return self.apply_task(
                run,
                TaskState(
                    task_id=str(event.task_id or ""),
                    task_spec=event.task_spec,
                    task_type=event.task_type,
                    state=event.state or "",
                    last_state_change=event.last_state_change,
                ),
            )
        if event.type == "spiff.workflow":
            if data.get("parent_task_id"):
                return False
            if event.message == "Workflow completed":
                return self.finish_run(run, completed=True)
            if event.message == "Workflow cancelled":
                return self.finish_run(run, completed=False)
            return False
        return False
