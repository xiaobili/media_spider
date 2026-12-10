"""Run creation, validation and cancellation."""

import asyncio
from weakref import WeakKeyDictionary

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, NotFoundError, ValidationError
from app.core.time import utc_now_iso
from app.db.models import ChangeSet, Library, MediaItem, Run
from app.domain.enums import ItemKind, RunKind, RunStatus

RUN_STATS_DEFAULTS: dict[str, int] = {
    "scanned": 0,
    "processed": 0,
    "skipped": 0,
    "missing": 0,
    "merged": 0,
    "parsed": 0,
    "matched": 0,
    "needs_review": 0,
    "rejected": 0,
}

TERMINAL_STATUSES = {
    RunStatus.COMPLETED.value,
    RunStatus.FAILED.value,
    RunStatus.CANCELLED.value,
    RunStatus.INTERRUPTED.value,
}

_create_locks: WeakKeyDictionary[
    asyncio.AbstractEventLoop, asyncio.Lock
] = WeakKeyDictionary()


def _create_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    return _create_locks.setdefault(loop, asyncio.Lock())


def default_stats() -> dict[str, int]:
    return dict(RUN_STATS_DEFAULTS)


RETRYABLE_RUN_STATUSES = {
    RunStatus.FAILED.value,
    RunStatus.CANCELLED.value,
    RunStatus.INTERRUPTED.value,
}


async def retry_run(
    db: AsyncSession,
    *,
    run_id: str,
    max_concurrent_runs: int = 1,
) -> Run:
    run = await db.get(Run, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    if run.status not in RETRYABLE_RUN_STATUSES:
        raise AppError(
            code=ErrorCode.RUN_STATE_INVALID, message="该运行状态不允许重试"
        )
    return await create_run(
        db,
        library_id=run.library_id,
        scan_mode=run.scan_mode,
        scope_item_id=run.scope_item_id,
        kind=run.kind,
        max_concurrent_runs=max_concurrent_runs,
    )


async def create_run(
    db: AsyncSession,
    *,
    library_id: str,
    scan_mode: str = "incremental",
    scope_item_id: str | None = None,
    kind: str = RunKind.IDENTIFY.value,
    max_concurrent_runs: int = 1,
) -> Run:
    """Serialize active-run checks and insertion within this process."""
    async with _create_lock():
        return await _create_run(
            db,
            library_id=library_id,
            scan_mode=scan_mode,
            scope_item_id=scope_item_id,
            kind=kind,
            max_concurrent_runs=max_concurrent_runs,
        )


async def _create_run(
    db: AsyncSession,
    *,
    library_id: str,
    scan_mode: str = "incremental",
    scope_item_id: str | None = None,
    kind: str = RunKind.IDENTIFY.value,
    max_concurrent_runs: int = 1,
) -> Run:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")

    if scope_item_id is not None:
        item = await db.get(MediaItem, scope_item_id)
        if item is None or item.library_id != library_id:
            raise ValidationError("scope_item_id 不属于该媒体库")
        if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
            raise ValidationError("单条目扫描只支持 movie / tv")

    library_active = await db.scalar(
        select(func.count())
        .select_from(Run)
        .where(
            Run.library_id == library_id,
            Run.status.in_([RunStatus.QUEUED.value, RunStatus.RUNNING.value]),
        )
    )
    if library_active:
        raise AppError(code=ErrorCode.RUN_ACTIVE, message="同一媒体库已有运行中的任务")

    applying = await db.scalar(
        select(func.count())
        .select_from(ChangeSet)
        .where(
            ChangeSet.library_id == library_id,
            ChangeSet.status == "applying",
        )
    )
    if applying:
        raise AppError(code=ErrorCode.LIBRARY_BUSY, message="同一媒体库正在应用变更单")

    global_active = await db.scalar(
        select(func.count())
        .select_from(Run)
        .where(Run.status.in_([RunStatus.QUEUED.value, RunStatus.RUNNING.value]))
    )
    if int(global_active or 0) >= max_concurrent_runs:
        raise AppError(code=ErrorCode.RUN_ACTIVE, message="已达到最大并发运行数")

    run = Run(
        library_id=library_id,
        kind=kind,
        scan_mode=scan_mode,
        scope_item_id=scope_item_id,
        status=RunStatus.QUEUED.value,
        stats_json=default_stats(),
    )
    db.add(run)
    await db.commit()
    return run


async def cancel_run(db: AsyncSession, run_id: str) -> Run:
    run = await db.get(Run, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    if run.status in TERMINAL_STATUSES:
        raise AppError(code=ErrorCode.RUN_NOT_CANCELLABLE, message="运行已结束，无法取消")
    if run.status == RunStatus.QUEUED.value:
        run.status = RunStatus.CANCELLED.value
        run.finished_at = utc_now_iso()
        await db.commit()
    return run


async def recover_interrupted_runs(db: AsyncSession) -> int:
    interrupted = 0
    runs = (
        await db.scalars(select(Run).where(Run.status == RunStatus.RUNNING.value))
    ).all()
    now = utc_now_iso()
    for run in runs:
        run.status = RunStatus.INTERRUPTED.value
        run.finished_at = now
        interrupted += 1
    if interrupted:
        await db.commit()
    return interrupted
