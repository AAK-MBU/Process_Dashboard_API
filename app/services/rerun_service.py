from sqlalchemy.orm import selectinload
from sqlmodel import Session, select

from app.adapters.registry import RerunAdapterRegistry
from app.models.enums import StepRunStatus
from app.models.process_run import ProcessRun
from app.models.process_step_run import ProcessStepRun, ProcessStepRunPublic


class StepRerunError(Exception):
    """A rerun was refused. ``status_code`` and ``detail`` become the HTTP error."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


async def rerun_step_run(session: Session, step_run_id: int) -> dict:
    """Rerun a failed step run through the rerun adapter (``POST .../rerun`` in v1 and v2).

    On success the step run goes back to PENDING and ``rerun_count`` goes up; on an
    adapter failure the failure details are stored on the step run.

    Returns:
        ``{"step_run": ProcessStepRunPublic, "rerun_result": {...}}``

    Raises:
        StepRerunError: 404 if the step run is missing, 400 if it cannot be rerun
    """
    statement = (
        select(ProcessStepRun)
        .where(ProcessStepRun.id == step_run_id)
        .options(selectinload(ProcessStepRun.run).selectinload(ProcessRun.steps))
    )
    step_run = session.exec(statement).first()
    if not step_run:
        raise StepRerunError(404, "Process step run not found")

    # Check if this specific step run can be rerun
    if not step_run.can_rerun:
        raise StepRerunError(400, "This step run cannot be rerun (can_rerun=False)")

    # Check if maximum reruns exceeded
    if step_run.rerun_count >= step_run.max_reruns:
        raise StepRerunError(400, f"Maximum reruns ({step_run.max_reruns}) exceeded for this step")

    # Check if step is in a rerunnable state (failed or stopped)
    if step_run.status not in [StepRunStatus.FAILED]:
        raise StepRerunError(
            400, f"Step must be in FAILED status to be rerun (current: {step_run.status})"
        )

    # Trigger external orchestrator rerun
    rerun_service = RerunService(session)
    try:
        rerun_result = await rerun_service.trigger_rerun(step_run_id)
    except ValueError as e:
        raise StepRerunError(400, str(e)) from e

    # Check if rerun was successful
    if rerun_result["result"] == "success":
        # Update internal state after successful orchestrator call
        step_run.rerun_count += 1
        step_run.status = StepRunStatus.PENDING
        step_run.started_at = None
        step_run.finished_at = None
        step_run.failure = None
    else:
        # Rerun failed - update failure message with error details
        step_run.failure = {
            "error": "Rerun failed",
            "message": rerun_result["message"],
            "adapter": rerun_result["adapter"],
            "result_type": rerun_result["result"],
        }

    session.add(step_run)
    session.commit()
    session.refresh(step_run)

    return {
        "step_run": ProcessStepRunPublic.model_validate(step_run),
        "rerun_result": rerun_result,
    }


class RerunService:
    """Service for handling process step run reruns."""

    def __init__(self, session: Session):
        self.session = session
        self.adapter = RerunAdapterRegistry.get_adapter()

    async def can_rerun(self, step_run_id: int) -> bool:
        """Check if the specified step run can be rerun."""
        step_run = self.session.get(ProcessStepRun, step_run_id)
        if not step_run or step_run.deleted_at:
            return False

        # Check if adapter supports rerun for this step
        return await self.adapter.can_rerun(step_run_id)

    async def trigger_rerun(self, step_run_id: int) -> dict:
        """Trigger a rerun of the specified step run."""
        step_run = self.session.get(ProcessStepRun, step_run_id)

        if not step_run or step_run.deleted_at:
            msg = f"Step run {step_run_id} not found or deleted."
            raise ValueError(msg)

        # Get the workitem_id from the step run's rerun_config
        workitem_id = step_run.rerun_config.get("workitem_id")

        if not workitem_id:
            msg = "Step run has no workitem_id in rerun_config"
            raise ValueError(msg)

        result, message = await self.adapter.trigger_rerun(step_run_id, workitem_id=workitem_id)

        return {
            "result": result.value,
            "message": message,
            "adapter": self.adapter.get_adapter_name(),
        }
