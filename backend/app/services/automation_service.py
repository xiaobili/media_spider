"""Scheduled library automation: run -> optional auto plan/apply (M6)."""

import asyncio
import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError
from app.db.models import ChangeSet, Library, Run
from app.db.session import Database
from app.services import changeset_service, run_service

logger = logging.getLogger(__name__)

RUN_TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
CHANGESET_TERMINAL = {"applied", "partially_applied", "failed", "undone"}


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


async def wait_for_run(
    database: Database, run_id: str, *, poll_interval: float = 1.0
) -> Run:
    while True:
        async with database.session_factory() as db:
            run = await db.get(Run, run_id)
        if run is not None and run.status in RUN_TERMINAL:
            return run
        await asyncio.sleep(poll_interval)


async def wait_for_changeset(
    database: Database, changeset_id: str, *, poll_interval: float = 0.2
) -> ChangeSet:
    while True:
        async with database.session_factory() as db:
            changeset = await db.get(ChangeSet, changeset_id)
        if changeset is not None and changeset.status in CHANGESET_TERMINAL:
            return changeset
        await asyncio.sleep(poll_interval)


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

        try:
            async with database.session_factory() as db:
                run = await run_service.create_run(
                    db,
                    library_id=library_id,
                    scan_mode="incremental",
                    max_concurrent_runs=settings.max_concurrent_runs,
                )
        except AppError as exc:
            logger.warning(
                "scheduled run skipped",
                extra={
                    "event": "automation.run.skipped",
                    "library_id": library_id,
                    "code": exc.code.value,
                },
            )
            return None

        runner.wake()
        run = await wait_for_run(database, run.id)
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
                await changeset_service.begin_apply(
                    db, changeset_id=changeset.id, op_ids=auto_ids
                )
            apply_manager.start_apply(changeset.id, auto_ids)
            await wait_for_changeset(database, changeset.id)
        except AppError as exc:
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
