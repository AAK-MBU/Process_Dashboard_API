"""Admin endpoints for data retention and cleanup operations."""

from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, status

from app.api.dependencies import RequireAdminKey
from app.db.database import SessionDep
from app.models import CleanupResult, CleanupStats
from app.services import DataRetentionService

router = APIRouter()


@router.post(
    "/cleanup/neutralize",
    response_model=CleanupResult,
    summary="Neutralize due runs",
    description=(
        "Manually trigger neutralization of runs that have exceeded "
        "their retention period. This removes personally identifiable "
        "information while keeping run records for statistics."
    ),
)
def trigger_cleanup(
    *,
    session: SessionDep,
    admin_key: RequireAdminKey,
    batch_size: int = Query(100, ge=1, le=1000, description="Number of runs to process"),
) -> CleanupResult:
    """Trigger manual cleanup of runs due for neutralization."""
    service = DataRetentionService(session)
    stats = service.neutralize_due_runs(batch_size=batch_size)

    return CleanupResult(
        total_found=stats["total_found"],
        neutralized=stats["neutralized"],
        failed=stats["failed"],
        errors=stats["errors"],
    )


@router.get(
    "/cleanup/stats",
    response_model=CleanupStats,
    summary="Get cleanup statistics",
    description="Get statistics about runs due for neutralization",
)
def get_cleanup_stats(
    *,
    session: SessionDep,
    admin_key: RequireAdminKey,
    limit: int = Query(10, ge=1, le=100, description="Max run IDs to return as sample"),
) -> CleanupStats:
    """Get statistics about runs due for neutralization."""
    service = DataRetentionService(session)
    due_runs = service.get_runs_due_for_neutralization(limit=limit)

    return CleanupStats(
        runs_due_for_neutralization=len(due_runs),
        sample_run_ids=[run.id for run in due_runs if run.id],
    )


def _spiff_event_store(request: Request):
    """Returnerer Spiff-lytterens buffer eller svarer 404, når lytteren er slået fra."""
    store = getattr(request.app.state, "spiff_events", None)
    if store is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Spiff event listener is disabled (SPIFF_EVENTS_ENABLED=false)",
        )
    return store


@router.get(
    "/spiff-events",
    summary="Recent Spiff events",
    description=(
        "Events received from Spiff Arena's event stream since the API started, oldest first. "
        "404 when the listener is disabled."
    ),
)
def list_spiff_events(
    *,
    request: Request,
    admin_key: RequireAdminKey,
    process_instance_id: str | None = Query(None, description="Only this Spiff instance"),
    after_seq: int = Query(0, ge=0, description="Only events with seq above this"),
    limit: int = Query(500, ge=1, le=5000, description="Max events (newest win)"),
    include_raw: bool = Query(False, description="Include the event as Spiff sent it"),
) -> dict[str, Any]:
    """Returnerer lytterens tællere og de gemte hændelser fra ringbufferen."""
    store = _spiff_event_store(request)
    events = store.query(
        process_instance_id=process_instance_id,
        after_seq=after_seq,
        limit=limit,
        include_raw=include_raw,
    )
    return {"listener": asdict(store.stats), "count": len(events), "events": events}


@router.delete(
    "/spiff-events",
    summary="Clear the Spiff event buffer",
    description="Empties the in-memory buffer. The capture file, if any, is left as it is.",
)
def clear_spiff_events(*, request: Request, admin_key: RequireAdminKey) -> dict[str, int]:
    """Tømmer ringbufferen og returnerer antallet af fjernede hændelser."""
    return {"removed": _spiff_event_store(request).clear()}
