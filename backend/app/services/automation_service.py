"""Scheduled library automation: run -> optional auto plan/apply (M6)."""

import asyncio
import logging
import time
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.db.models import ChangeSet, Library, Run
from app.db.session import Database
from app.services import changeset_service, run_service

logger = logging.getLogger(__name__)

RUN_TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
CHANGESET_TERMINAL = {"applied", "partially_applied", "failed", "undone"}
GLOBAL_BUSY_WAIT_SECONDS = 600.0
GLOBAL_BUSY_POLL_SECONDS = 2.0


async def has_open_changeset(db: AsyncSession, library_id: str) -> bool:
    changeset = await db.scalar(
        select(ChangeSet)
        .where(
            ChangeSet.library_id == library_id,
            ChangeSet.status.in_(["planned", "applying", "partially_applied"]),
        )
        .limit(1)
    )
    return changeset is not None


async def _active_run_counts(database: Database, library_id: str) -> tuple[int, int]:
    async with database.session_factory() as db:
        library_active = await db.scalar(
            select(func.count())
            .select_from(Run)
            .where(
                Run.library_id == library_id,
                Run.status.in_(["queued", "running"]),
            )
        )
        global_active = await db.scalar(
            select(func.count())
            .select_from(Run)
            .where(Run.status.in_(["queued", "running"]))
        )
    return int(library_active or 0), int(global_active or 0)


async def wait_for_capacity(
    database: Database,
    library_id: str,
    *,
    max_wait_seconds: float = GLOBAL_BUSY_WAIT_SECONDS,
) -> bool:
    """Wait for global run capacity; return False if this library is busy."""
    deadline = time.monotonic() + max_wait_seconds
    while True:
        library_active, global_active = await _active_run_counts(database, library_id)
        if library_active:
            return False
        if global_active == 0:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        await asyncio.sleep(min(GLOBAL_BUSY_POLL_SECONDS, remaining))


async def wait_for_run(
    database: Database, run_id: str, *, poll_interval: float = 1.0
) -> Run | None:
    while True:
        async with database.session_factory() as db:
            run = await db.get(Run, run_id)
        if run is None:
            return None
        if run.status in RUN_TERMINAL:
            return run
        await asyncio.sleep(poll_interval)


async def wait_for_changeset(
    database: Database, changeset_id: str, *, poll_interval: float = 0.2
) -> ChangeSet | None:
    while True:
        async with database.session_factory() as db:
            changeset = await db.get(ChangeSet, changeset_id)
        if changeset is None:
            return None
        if changeset.status in CHANGESET_TERMINAL:
            return changeset
        await asyncio.sleep(poll_interval)


async def _create_scheduled_run(
    database: Database, library_id: str, settings: Settings
) -> Run | None:
    while True:
        try:
            async with database.session_factory() as db:
                return await run_service.create_run(
                    db,
                    library_id=library_id,
                    scan_mode="incremental",
                    max_concurrent_runs=settings.max_concurrent_runs,
                )
        except AppError as exc:
            if exc.code is not ErrorCode.RUN_ACTIVE:
                logger.warning(
                    "scheduled run skipped",
                    extra={
                        "event": "automation.run.skipped",
                        "library_id": library_id,
                        "code": exc.code.value,
                    },
                )
                return None
            if not await wait_for_capacity(database, library_id):
                logger.warning(
                    "scheduled run skipped: run capacity unavailable",
                    extra={
                        "event": "automation.run.skipped",
                        "library_id": library_id,
                        "code": exc.code.value,
                    },
                )
                return None


async def run_library_once(
    database: Database,
    *,
    library_id: str,
    runner: Any,
    apply_manager: Any,
    settings: Settings,
) -> str | None:
    """Run one incremental identification, then chain auto plan/apply."""
    try:
        async with database.session_factory() as db:
            library = await db.get(Library, library_id)
            if library is None or not library.enabled:
                return None
            apply_policy = library.apply_policy

        run = await _create_scheduled_run(database, library_id, settings)
        if run is None:
            return None

        runner.wake()
        run = await wait_for_run(database, run.id)
        if run is None:
            return None
        if run.status != "completed":
            return run.status
        processed = int((run.stats_json or {}).get("processed", 0) or 0)
        if processed <= 0 or apply_policy != "auto":
            return run.status

        async with database.session_factory() as db:
            if await has_open_changeset(db, library_id):
                logger.info(
                    "auto chain skipped: open changeset exists",
                    extra={"event": "automation.chain.skipped", "library_id": library_id},
                )
                return run.status

        try:
            async with database.session_factory() as db:
                changeset = await changeset_service.create_changeset(
                    db,
                    library_id=library_id,
                    public_base_url=settings.public_base_url,
                )
                operations = await changeset_service.get_operations(db, changeset.id)
        except AppError as exc:
            logger.warning(
                "auto chain changeset skipped",
                extra={
                    "event": "automation.chain.skipped",
                    "library_id": library_id,
                    "code": exc.code.value,
                },
            )
            return run.status

        auto_ids = changeset_service.auto_operation_ids(operations)
        if not auto_ids:
            return run.status

        try:
            async with database.session_factory() as db:
                _, effective_ids = await changeset_service.begin_apply(
                    db, changeset_id=changeset.id, op_ids=auto_ids
                )
            apply_manager.start_apply(changeset.id, effective_ids)
            await wait_for_changeset(database, changeset.id)
        except AppError as exc:
            await changeset_service.delete_changeset(database, changeset.id)
            logger.warning(
                "auto apply skipped",
                extra={
                    "event": "automation.apply.skipped",
                    "library_id": library_id,
                    "code": exc.code.value,
                },
            )
        return run.status
    except Exception:
        logger.exception(
            "automation cycle failed",
            extra={"event": "automation.failed", "library_id": library_id},
        )
        return None
