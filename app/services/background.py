"""Baggrundsjob, der kører i API-processen (startes i ``lifespan``).

- Afstemning mod Spiff (``SPIFF_RECONCILE_INTERVAL_SECONDS``, kræver ``SPIFF_URL``): kort
  efter start og derefter med fast interval. Rydder også gamle Spiff-hændelser op.
- Afsender af notifikationer (``NOTIFY_SEND_INTERVAL_SECONDS``) og dagligt fristjob
  (``NOTIFY_DEADLINE_TIME``, dansk tid; også ved start, hvis tidspunktet er passeret).
  Kører kun med ``NOTIFICATIONS_ENABLED``.

Jobbene kører i tråde (``asyncio.to_thread``) med egne sessioner. En fejl logges, og
jobbet fortsætter ved næste tidspunkt.
"""

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlmodel import Session

from app.core.config import settings
from app.db.database import engine
from app.integrations.spiff import SpiffClient
from app.services import notifications, spiff_sync

logger = logging.getLogger(__name__)

_DK = ZoneInfo("Europe/Copenhagen")
_STARTUP_DELAY_SECONDS = 5


async def _every(name: str, interval: float, job: Callable[[], Any], first: float) -> None:
    await asyncio.sleep(first)
    while True:
        try:
            await asyncio.to_thread(job)
        except Exception:  # noqa: BLE001 - jobbet skal køre videre
            logger.exception("Background job %s failed", name)
        await asyncio.sleep(interval)


def seconds_until(clock: str, now: datetime | None = None) -> float:
    """Sekunder til næste gang klokken er ``clock`` (HH:MM) i dansk tid."""
    now = now or datetime.now(_DK)
    hour, minute = (int(part) for part in clock.split(":"))
    target = datetime.combine(now.date(), time(hour, minute), tzinfo=_DK)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def _reconcile_job() -> None:
    spiff_sync.reconcile_open_runs(SpiffClient.from_settings())
    spiff_sync.purge_old_events()


def _send_job() -> None:
    with Session(engine) as db:
        result = notifications.send_pending(db)
    if any(result.values()):
        logger.info("Notifications: %s", result)


def _deadline_job() -> None:
    with Session(engine) as db:
        count = notifications.check_deadlines(db)
    logger.info("Deadline notifications queued: %s", count)


async def _daily(clock: str, job: Callable[[], Any]) -> None:
    # Er dagens tidspunkt passeret, køres jobbet ved start (dedup forhindrer dobbelt mail).
    if datetime.now(_DK).strftime("%H:%M") >= clock:
        await asyncio.sleep(_STARTUP_DELAY_SECONDS)
        try:
            await asyncio.to_thread(job)
        except Exception:  # noqa: BLE001
            logger.exception("Daily deadline job failed")
    while True:
        await asyncio.sleep(seconds_until(clock))
        try:
            await asyncio.to_thread(job)
        except Exception:  # noqa: BLE001
            logger.exception("Daily deadline job failed")


def start_jobs() -> list[asyncio.Task]:
    """Start de slåede-til job og returnér deres tasks (annulleres ved nedlukning)."""
    tasks = []
    if settings.SPIFF_URL and settings.SPIFF_RECONCILE_INTERVAL_SECONDS > 0:
        tasks.append(
            asyncio.create_task(
                _every(
                    "reconcile",
                    settings.SPIFF_RECONCILE_INTERVAL_SECONDS,
                    _reconcile_job,
                    _STARTUP_DELAY_SECONDS,
                )
            )
        )
    if settings.NOTIFICATIONS_ENABLED:
        tasks.append(
            asyncio.create_task(
                _every(
                    "notify-send",
                    max(settings.NOTIFY_SEND_INTERVAL_SECONDS, 1),
                    _send_job,
                    _STARTUP_DELAY_SECONDS,
                )
            )
        )
        tasks.append(asyncio.create_task(_daily(settings.NOTIFY_DEADLINE_TIME, _deadline_job)))
    return tasks


async def stop_jobs(tasks: list[asyncio.Task]) -> None:
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            pass
