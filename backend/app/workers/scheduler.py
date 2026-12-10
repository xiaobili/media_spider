"""Per-library APScheduler integration (M6).

Schedules live in ``libraries.schedule_json``; jobs are rebuilt from the
database at startup and kept in sync by the library API. The job body delegates
to ``automation_service.run_library_once`` so scheduling stays thin.
"""

import asyncio
import logging
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.base import BaseTrigger
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select

from app.core.config import Settings
from app.db.models import Library
from app.db.session import Database
from app.services import automation_service

logger = logging.getLogger(__name__)

JOB_PREFIX = "library:"


def build_trigger(schedule: Any, timezone: str) -> BaseTrigger | None:
    """Build an APScheduler trigger from a library schedule dict."""
    if not isinstance(schedule, dict) or not schedule.get("enabled"):
        return None
    try:
        zone = ZoneInfo(timezone)
        mode = schedule.get("mode") or "interval"
        if mode == "cron":
            cron = schedule.get("cron")
            if not isinstance(cron, str) or not cron.strip():
                return None
            return CronTrigger.from_crontab(cron, timezone=zone)
        minutes = int(schedule.get("interval_minutes", 60))
        if minutes < 1:
            return None
        return IntervalTrigger(minutes=minutes, timezone=zone)
    except (TypeError, ValueError, KeyError, ZoneInfoNotFoundError):
        return None


class SchedulerService:
    def __init__(
        self,
        database: Database,
        *,
        runner: Any,
        apply_manager: Any,
        settings: Settings,
    ) -> None:
        self.database = database
        self.runner = runner
        self.apply_manager = apply_manager
        self.settings = settings
        self.scheduler = AsyncIOScheduler(timezone=ZoneInfo(settings.tz))
        self._job_tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        if not self.settings.scheduler_enabled:
            logger.info("scheduler disabled", extra={"event": "scheduler.disabled"})
            return
        self.scheduler.start()
        async with self.database.session_factory() as db:
            libraries = list(
                await db.scalars(select(Library).where(Library.enabled.is_(True)))
            )
        for library in libraries:
            self.sync_library(library)

    async def stop(self) -> None:
        tasks = [task for task in self._job_tasks if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._job_tasks.clear()
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
            await asyncio.sleep(0)

    def sync_library(self, library: Library) -> None:
        if not self.settings.scheduler_enabled:
            return
        job_id = f"{JOB_PREFIX}{library.id}"
        trigger = build_trigger(library.schedule_json or {}, self.settings.tz)
        if trigger is None:
            if isinstance(library.schedule_json, dict) and library.schedule_json.get(
                "enabled"
            ):
                logger.warning(
                    "invalid library schedule; job skipped",
                    extra={
                        "event": "scheduler.trigger.invalid",
                        "library_id": library.id,
                    },
                )
            self._remove(job_id)
            return
        if not library.enabled:
            self._remove(job_id)
            return
        self.scheduler.add_job(
            self._run_job,
            trigger=trigger,
            args=[library.id],
            id=job_id,
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

    def remove_library(self, library_id: str) -> None:
        self._remove(f"{JOB_PREFIX}{library_id}")

    def _remove(self, job_id: str) -> None:
        if self.scheduler.get_job(job_id) is not None:
            self.scheduler.remove_job(job_id)

    async def _run_job(self, library_id: str) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._job_tasks.add(task)
        try:
            await automation_service.run_library_once(
                self.database,
                library_id=library_id,
                runner=self.runner,
                apply_manager=self.apply_manager,
                settings=self.settings,
            )
        except Exception:
            logger.exception(
                "scheduled library job failed",
                extra={"event": "scheduler.job.failed", "library_id": library_id},
            )
        finally:
            if task is not None:
                self._job_tasks.discard(task)
