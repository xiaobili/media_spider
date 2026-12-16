"""Background application/undo tasks for change sets."""

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select

from app.adapters.base import close_adapter
from app.core.config import Settings
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
from app.db.session import Database, retry_on_sqlite_busy
from app.pipeline.execution.status import (
    changeset_status_after_apply,
    changeset_status_after_undo,
)
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services import emby_service, notification_service
from app.services.backup_service import BackupStore
from app.services.endpoint_service import build_adapter

logger = logging.getLogger(__name__)


class ApplyManager:
    def __init__(self, database: Database, settings: Settings) -> None:
        self.database = database
        self.settings = settings
        self.coordinator = WriteCoordinator()
        self.backup_store = BackupStore(database, settings.backups_files_dir)
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def start_apply(
        self, changeset_id: str, op_ids: Sequence[str] | None = None
    ) -> None:
        self._start("apply", changeset_id, op_ids)

    def start_undo(
        self, changeset_id: str, op_ids: Sequence[str] | None = None
    ) -> None:
        self._start("undo", changeset_id, op_ids)

    def _start(
        self, action: str, changeset_id: str, op_ids: Sequence[str] | None
    ) -> None:
        existing = self._tasks.get(changeset_id)
        task = asyncio.create_task(
            self._run_after(existing, action, changeset_id, op_ids)
        )
        self._tasks[changeset_id] = task

        def _cleanup(done: asyncio.Task[None]) -> None:
            if self._tasks.get(changeset_id) is done:
                self._tasks.pop(changeset_id, None)

        task.add_done_callback(_cleanup)

    async def _run_after(
        self,
        existing: asyncio.Task[None] | None,
        action: str,
        changeset_id: str,
        op_ids: Sequence[str] | None,
    ) -> None:
        if existing is not None and not existing.done():
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await existing
        await self._run(action, changeset_id, op_ids)

    async def _run(
        self, action: str, changeset_id: str, op_ids: Sequence[str] | None
    ) -> None:
        try:
            async with self.database.session_factory() as db:
                changeset = await db.get(ChangeSet, changeset_id)
                if changeset is None:
                    return
                library = await db.get(Library, changeset.library_id)
                endpoint = (
                    await db.get(Endpoint, library.endpoint_id)
                    if library is not None
                    else None
                )
            if library is None or endpoint is None:
                raise RuntimeError("媒体库或端点不存在")
            adapter = build_adapter(endpoint)
            try:
                executor = ChangesetExecutor(
                    self.database,
                    library,
                    endpoint,
                    adapter,
                    self.backup_store,
                    self.coordinator,
                )
                if action == "apply":
                    await executor.apply(changeset_id, op_ids)
                else:
                    await executor.undo(changeset_id, op_ids)
            finally:
                await close_adapter(adapter)
            if action == "apply":
                await emby_service.refresh_after_apply(
                    self.database, library.id, changeset_id=changeset_id
                )
            await self._notify_terminal(changeset_id)
        except Exception as exc:
            logger.exception(
                "changeset execution failed",
                extra={"event": "changeset.execution", "changeset_id": changeset_id},
            )
            await self._fail(changeset_id, exc, action=action)

    async def _fail(
        self, changeset_id: str, exc: Exception, *, action: str | None = None
    ) -> None:
        async def persist() -> bool:
            async with self.database.session_factory() as db:
                changeset = await db.get(ChangeSet, changeset_id)
                if changeset is None or changeset.status != "applying":
                    return False
                running = (
                    await db.scalars(
                        select(ChangeOp).where(
                            ChangeOp.changeset_id == changeset_id,
                            ChangeOp.status == "running",
                        )
                    )
                ).all()
                is_undo = action == "undo" or any(
                    (operation.payload_json or {}).get("action") == "undo"
                    for operation in running
                )
                error_text = str(exc) or exc.__class__.__name__
                for operation in running:
                    if is_undo:
                        operation.status = "applied"
                        operation.error = f"撤销失败: {error_text}"
                    else:
                        operation.status = "failed"
                        operation.error = error_text
                    payload: dict[str, Any] = dict(operation.payload_json or {})
                    payload.pop("action", None)
                    operation.payload_json = payload
                operations = list(
                    await db.scalars(
                        select(ChangeOp).where(
                            ChangeOp.changeset_id == changeset_id
                        )
                    )
                )
                changeset.status = (
                    changeset_status_after_undo(operations)
                    if is_undo
                    else changeset_status_after_apply(operations)
                )
                await db.commit()
                return True

        transitioned = False
        try:
            transitioned = await retry_on_sqlite_busy(persist)
        except Exception:
            logger.exception(
                "failed to persist execution failure",
                extra={"event": "changeset.execution.fail", "changeset_id": changeset_id},
            )
        if transitioned:
            await self._notify_terminal(changeset_id)

    async def wait_for_idle(self, max_wait_seconds: float = 10.0) -> None:
        """Wait for in-flight apply/undo tasks (including terminal notifications)."""
        tasks = [task for task in self._tasks.values() if not task.done()]
        if tasks:
            await asyncio.wait(tasks, timeout=max_wait_seconds)

    async def _notify_terminal(self, changeset_id: str) -> None:
        try:
            async with self.database.session_factory() as db:
                changeset = await db.get(ChangeSet, changeset_id)
                if changeset is None:
                    return
                event = notification_service.changeset_event(changeset.status)
                if event is None:
                    return
                payload = {
                    "library_id": changeset.library_id,
                    "changeset_id": changeset.id,
                    "status": changeset.status,
                    "stats": dict(changeset.stats_json or {}),
                }
            await notification_service.notify(self.database, event, payload)
        except Exception:
            logger.warning(
                "changeset notification failed",
                exc_info=True,
                extra={"event": "notification.changeset", "changeset_id": changeset_id},
            )

    async def stop(self) -> None:
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
