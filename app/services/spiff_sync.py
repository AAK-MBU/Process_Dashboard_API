"""Hændelser fra Spiffs event stream og afstemning mod Spiffs ``task-info``.

``store_and_apply`` gemmer en hændelse i ``spiff_event`` og behandler den i samme
transaktion (``StepStatusService.apply_event``). Fejler behandlingen, gemmes hændelsen
alligevel med fejlteksten i ``error``. Først når hændelsen er gemt, må lytteren kvittere;
kan den ikke gemmes (fx databasen er nede), rejses fejlen, og Spiff sender den igen.

``reconcile_run`` læser instansens tasks i ``task-info`` og instansens status og kalder
de samme statusfunktioner. Den bruges lige efter API'ets egne kald til Spiff (start og
afsendelse), ved "Åbn opgave" på en task, der ikke længere er klar, og af
baggrundsjobbet (``reconcile_open_runs``) for kørsler med åbne steps.
"""

import logging
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, exists
from sqlmodel import Session, select

from app.core.config import settings
from app.db.database import engine
from app.integrations.spiff import SpiffClient, SpiffError
from app.models import ProcessRun, ProcessStepRun, SpiffEvent, StepRunStatus
from app.models.enums import ProcessRunStatus
from app.models.notifications import naive_utc_now
from app.services.step_status import STATUS_LOCK, StepStatusService, TaskState, spiff_model_for

logger = logging.getLogger(__name__)

# Spiffs instansstatus, der afslutter kørslen: complete → gennemført, terminated → annulleret.
_FINISHED = {"complete": True, "terminated": False}


def _text(value: Any, length: int) -> str | None:
    if value is None:
        return None
    return str(value)[:length]


def event_row(event: dict[str, Any]) -> SpiffEvent:
    """``SpiffEvent`` ud fra hændelsen, som Spiff sendte den."""
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    changed = data.get("last_state_change")
    try:
        last_state_change = float(changed) if changed not in (None, "") else None
    except (TypeError, ValueError):
        last_state_change = None
    return SpiffEvent(
        id=_text(event.get("id"), 36) or "",
        type=_text(event.get("type"), 30) or "",
        process_instance_id=_text(data.get("process_instance_id"), 50),
        task_id=_text(data.get("task_id"), 36),
        task_spec=_text(data.get("task_spec"), 255),
        task_type=_text(data.get("task_type"), 50),
        state=_text(data.get("state"), 20),
        message=_text(data.get("message"), 255),
        last_state_change=last_state_change,
        data=data,
    )


def store_and_apply(event: dict[str, Any]) -> bool:
    """Gem hændelsen og behandl den. Kendes hændelsens id allerede, sker intet.

    Args:
        event: Hændelsen fra Spiff med ``id``, ``type`` og ``data``.

    Returns:
        Om hændelsen var ny.

    Raises:
        Exception: Hændelsen kunne ikke gemmes. Lytteren må da ikke kvittere.
    """
    row = event_row(event)
    if not row.id:
        raise ValueError("event has no id")
    with STATUS_LOCK, Session(engine) as db:
        if db.get(SpiffEvent, row.id) is not None:
            return False
        db.add(row)
        try:
            db.flush()
            service = StepStatusService(db)  # skal leve til commit (se StepStatusService)
            service.apply_event(row)
            row.processed_at = naive_utc_now()
            db.add(row)
            db.commit()
            return True
        except Exception as e:  # noqa: BLE001 - hændelsen gemmes med fejlen
            db.rollback()
            logger.exception("Spiff event %s could not be applied", row.id)
            failed = event_row(event)
            failed.error = f"{type(e).__name__}: {e}"[:2000]
            db.add(failed)
            db.commit()
            return True


def reconcile_run(
    db: Session,
    spiff: SpiffClient,
    run_id: int,
    *,
    submitted: tuple[int, dict | None, str] | None = None,
    error_message: str | None = None,
) -> int:
    """Afstem én kørsel mod Spiff og commit.

    Args:
        db: Sessionen. Ikke-committede ændringer på kørslens objekter kasseres.
        spiff: Spiff-klienten.
        run_id: Kørslen.
        submitted: (step-run-id, udfald, az-ident) for en task, brugeren lige har sendt.
            Udfaldet og ``last_modified_by`` gemmes i samme transaktion.
        error_message: Spiffs fejltekst fra kaldet, der lægges på fejlede tasks.

    Returns:
        Antal ændrede tasks/kørsler.

    Raises:
        SpiffError: Spiff svarede ikke. Intet er ændret.
    """
    with STATUS_LOCK:
        db.expire_all()
        run = db.get(ProcessRun, run_id)
        if run is None or not run.spiff_instance_id:
            return 0
        if submitted is not None:
            step_run = db.get(ProcessStepRun, submitted[0])
            if step_run is not None:
                step_run.outcome = submitted[1]
                step_run.last_modified_by = submitted[2]
                db.add(step_run)
        model = spiff_model_for(db, run)
        if not model:
            db.commit()
            return 0
        try:
            tasks = spiff.list_tasks(model, run.spiff_instance_id)
            status = spiff.instance_status(model, run.spiff_instance_id)
        except SpiffError:
            db.commit()
            raise
        service = StepStatusService(db)
        changed = service.apply_tasks(
            run,
            [
                TaskState(
                    task_id=t.guid,
                    task_spec=t.task_spec,
                    task_type=t.type,
                    state=(t.state or "").upper(),
                    message=error_message if (t.state or "").upper() == "ERROR" else None,
                    last_state_change=t.last_state_change,
                )
                for t in tasks
            ],
        )
        if status in _FINISHED and service.finish_run(run, completed=_FINISHED[status]):
            changed += 1
        db.commit()
        return changed


def reconcile_quietly(db: Session, spiff: SpiffClient, run_id: int, **kwargs: Any) -> None:
    """``reconcile_run``, hvor en Spiff-fejl kun logges (lytteren og jobbet retter senere)."""
    try:
        reconcile_run(db, spiff, run_id, **kwargs)
    except SpiffError as e:
        logger.warning("Reconciliation of run %s failed: %s", run_id, e)


def open_run_ids(db: Session, limit: int) -> list[int]:
    """Kørsler med en Spiff-instans og et åbent step (pending, ventende, kørende eller
    fejlet), som ikke er afsluttet eller annulleret. Længst tid siden ændring først."""
    open_step = exists().where(
        ProcessStepRun.run_id == ProcessRun.id,
        ProcessStepRun.deleted_at.is_(None),
        ProcessStepRun.status.in_(
            [
                StepRunStatus.PENDING,
                StepRunStatus.ACTION_REQUIRED,
                StepRunStatus.RUNNING,
                StepRunStatus.FAILED,
            ]
        ),
    )
    return list(
        db.exec(
            select(ProcessRun.id)
            .where(
                ProcessRun.spiff_instance_id.is_not(None),
                ProcessRun.deleted_at.is_(None),
                ProcessRun.status.in_(
                    [ProcessRunStatus.PENDING, ProcessRunStatus.RUNNING, ProcessRunStatus.FAILED]
                ),
                open_step,
            )
            .order_by(ProcessRun.updated_at, ProcessRun.id)
            .limit(limit)
        ).all()
    )


def reconcile_open_runs(spiff: SpiffClient, limit: int | None = None) -> dict[str, int]:
    """Afstem alle kørsler med åbne steps (baggrundsjobbet).

    Returns:
        Antal afstemte kørsler (``runs``), ændringer (``changed``) og fejl (``errors``).
    """
    result = {"runs": 0, "changed": 0, "errors": 0}
    with Session(engine) as db:
        ids = open_run_ids(db, limit or settings.SPIFF_RECONCILE_BATCH_SIZE)
        for run_id in ids:
            result["runs"] += 1
            try:
                result["changed"] += reconcile_run(db, spiff, run_id)
            except SpiffError as e:
                result["errors"] += 1
                logger.warning("Reconciliation of run %s failed: %s", run_id, e)
            except Exception:  # noqa: BLE001 - én kørsel må ikke stoppe resten
                db.rollback()
                result["errors"] += 1
                logger.exception("Reconciliation of run %s failed", run_id)
    if result["changed"]:
        logger.info("Reconciliation: %s", result)
    return result


def purge_old_events(days: int | None = None) -> int:
    """Slet hændelser ældre end ``SPIFF_EVENTS_RETENTION_DAYS`` (0 = behold alle)."""
    days = settings.SPIFF_EVENTS_RETENTION_DAYS if days is None else days
    if days <= 0:
        return 0
    cutoff = naive_utc_now() - timedelta(days=days)
    with Session(engine) as db:
        result = db.exec(delete(SpiffEvent).where(SpiffEvent.received_at < cutoff))
        db.commit()
        return int(result.rowcount or 0)
