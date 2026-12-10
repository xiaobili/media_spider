"""Run endpoints. The SSE stream is implemented here; CRUD is added alongside."""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, cast

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_database,
    get_db_session,
    get_settings,
    require_csrf,
    require_user,
)
from app.api.mappers import run_accepted, run_to_dto, stats_from_json
from app.api.schemas import (
    PageDTO,
    RunAcceptedDTO,
    RunCancelAckDTO,
    RunCreateDTO,
    RunDTO,
    RunStatusLiteral,
    ScanModeLiteral,
)
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.db.models import Run, RunLog
from app.db.session import Database
from app.services import run_service
from app.workers.events import EventBus

router = APIRouter(prefix="/api/runs", tags=["runs"])

TERMINAL_RUN_STATUSES = {"completed", "failed", "cancelled", "interrupted"}
HEARTBEAT_SECONDS = 15


def _sse(event: str, data: dict[str, Any], event_id: str | None = None) -> str:
    lines: list[str] = []
    if event_id:
        lines.append(f"id: {event_id}")
    lines.append(f"event: {event}")
    lines.append(f"data: {json.dumps(data, ensure_ascii=False)}")
    return "\n".join(lines) + "\n\n"


def _log_payload(log: RunLog) -> dict[str, Any]:
    return {
        "id": log.id,
        "level": log.level,
        "message": log.message,
        "at": log.created_at,
    }


@router.post("", response_model=RunAcceptedDTO, status_code=202)
async def create_run(
    payload: RunCreateDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> RunAcceptedDTO:
    run = await run_service.create_run(
        db,
        library_id=payload.library_id,
        scan_mode=payload.scan_mode,
        scope_item_id=payload.scope_item_id,
        max_concurrent_runs=settings.max_concurrent_runs,
    )
    runner = request.app.state.runner
    if runner is not None:
        runner.wake()
    return run_accepted(run)


@router.get("", response_model=PageDTO[RunDTO])
async def list_runs(
    library_id: str | None = Query(default=None),
    status_values: list[RunStatusLiteral] | None = Query(default=None, alias="status"),
    scan_mode: ScanModeLiteral | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PageDTO[RunDTO]:
    conditions = []
    if library_id is not None:
        conditions.append(Run.library_id == library_id)
    if status_values:
        conditions.append(Run.status.in_(list(status_values)))
    if scan_mode is not None:
        conditions.append(Run.scan_mode == scan_mode)

    total = await db.scalar(select(func.count()).select_from(Run).where(*conditions))
    rows = (
        await db.scalars(
            select(Run)
            .where(*conditions)
            .order_by(Run.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return PageDTO(
        items=[run_to_dto(run) for run in rows],
        page=page,
        page_size=page_size,
        total=int(total or 0),
    )


@router.get("/{run_id}", response_model=RunDTO)
async def get_run(
    run_id: str,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> RunDTO:
    run = await db.get(Run, run_id)
    if run is None:
        raise NotFoundError("运行不存在")
    return run_to_dto(run)


@router.post("/{run_id}/retry", response_model=RunAcceptedDTO, status_code=202)
async def retry_run(
    run_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> RunAcceptedDTO:
    run = await run_service.retry_run(
        db, run_id=run_id, max_concurrent_runs=settings.max_concurrent_runs
    )
    runner = request.app.state.runner
    if runner is not None:
        runner.wake()
    return run_accepted(run)


@router.post("/{run_id}/cancel", response_model=RunCancelAckDTO, status_code=202)
async def cancel_run(
    run_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> RunCancelAckDTO:
    run = await run_service.cancel_run(db, run_id)
    runner = request.app.state.runner
    if runner is not None and run.status == "running":
        runner.request_cancel(run_id)
    return RunCancelAckDTO(
        id=run.id, status=cast(RunStatusLiteral, run.status)
    )


@router.get("/{run_id}/events")
async def run_events(
    run_id: str,
    request: Request,
    context: AuthContext = Depends(require_user),
    database: Database = Depends(get_database),
) -> StreamingResponse:
    async with database.session_factory() as db:
        if await db.get(Run, run_id) is None:
            raise NotFoundError("运行不存在")

    bus: EventBus = request.app.state.events
    last_event_id = request.headers.get("Last-Event-ID")

    async def stream() -> AsyncIterator[str]:
        queue = bus.subscribe(run_id)
        last_log_id = last_event_id
        try:
            async with database.session_factory() as db:
                run = await db.get(Run, run_id)
                if run is None:
                    return
                yield _sse("snapshot", run_to_dto(run).model_dump())

                statement = select(RunLog).where(RunLog.run_id == run_id)
                if last_event_id:
                    statement = statement.where(RunLog.id > last_event_id)
                logs = (
                    await db.scalars(
                        statement.order_by(RunLog.created_at, RunLog.id)
                    )
                ).all()
                for log in logs:
                    yield _sse("log", _log_payload(log), log.id)
                    last_log_id = log.id

                status = run.status
                stats = stats_from_json(run.stats_json).model_dump()
                error = run.error

            while True:
                try:
                    event = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break
                if (
                    event.event == "log"
                    and last_log_id
                    and event.id
                    and event.id <= last_log_id
                ):
                    continue
                yield _sse(event.event, event.data, event.id)
                if event.event == "done":
                    return

            if status in TERMINAL_RUN_STATUSES:
                yield _sse("done", {"status": status, "stats": stats, "error": error})
                return

            while True:
                try:
                    event = await asyncio.wait_for(
                        queue.get(), timeout=HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    yield _sse("heartbeat", {})
                    continue
                if (
                    event.event == "log"
                    and last_log_id
                    and event.id
                    and event.id <= last_log_id
                ):
                    continue
                yield _sse(event.event, event.data, event.id)
                if event.event == "done":
                    return
        finally:
            bus.unsubscribe(run_id, queue)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
