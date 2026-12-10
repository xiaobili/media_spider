"""Apply/undo executor for change sets.

Operations run as independent short transactions with CAS transitions.
Items are grouped and executed concurrently under library/endpoint write
semaphores; operations inside one item keep their planned order.
"""

import asyncio
import hashlib
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.adapters.base import MediaEndpoint, build_endpoint_path
from app.core.time import utc_now_iso
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.domain.enums import ItemKind, OpKind, OpStatus
from app.pipeline.parser import season_dir_index
from app.services.backup_service import BackupStore

BACKUP_LIMIT_BYTES = 20 * 1024 * 1024
KIND_ORDER = {
    OpKind.MKDIR.value: 0,
    OpKind.RENAME.value: 1,
    OpKind.MOVE.value: 1,
    OpKind.WRITE_TEXT.value: 2,
    OpKind.UPLOAD.value: 2,
}


class ExecutionError(Exception):
    pass


class WriteCoordinator:
    """Shared write semaphores per library and per endpoint (across libraries)."""

    def __init__(self) -> None:
        self._library: dict[str, asyncio.Semaphore] = {}
        self._endpoint: dict[str, asyncio.Semaphore] = {}

    def library_semaphore(self, library_id: str, capacity: int) -> asyncio.Semaphore:
        semaphore = self._library.get(library_id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(max(1, capacity))
            self._library[library_id] = semaphore
        return semaphore

    def endpoint_semaphore(self, endpoint_id: str, capacity: int) -> asyncio.Semaphore:
        semaphore = self._endpoint.get(endpoint_id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(max(1, capacity))
            self._endpoint[endpoint_id] = semaphore
        return semaphore


@dataclass(frozen=True, slots=True)
class ApplyResult:
    inverse: dict[str, Any]


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _show_dir(path: str) -> str:
    dirs = [segment for segment in path.split("/") if segment][:-1]
    index = season_dir_index(dirs)
    if index is not None:
        return "/" + "/".join(dirs[:index]) if index > 0 else "/"
    return _dirname(path)


class ChangesetExecutor:
    def __init__(
        self,
        database: Database,
        library: Library,
        endpoint: Endpoint,
        adapter: MediaEndpoint,
        backup_store: BackupStore,
        coordinator: WriteCoordinator,
    ) -> None:
        self.database = database
        self.library = library
        self.endpoint = endpoint
        self.adapter = adapter
        self.backup_store = backup_store
        self.coordinator = coordinator

    def _adapter_path(self, logical_path: str) -> str:
        return build_endpoint_path(
            self.endpoint.root_path, self.library.root_path, logical_path
        )

    async def apply(
        self, changeset_id: str, op_ids: Sequence[str] | None = None
    ) -> None:
        operations = await self._load_operations(
            changeset_id,
            statuses=[OpStatus.PENDING.value, OpStatus.RUNNING.value],
            op_ids=op_ids,
        )
        if not operations:
            return
        capabilities = await self.adapter.capabilities(refresh=False)
        endpoint_cap = max(1, int(capabilities.concurrency_limit))
        library_cap = max(1, min(self.library.write_concurrency, endpoint_cap))
        library_semaphore = self.coordinator.library_semaphore(
            self.library.id, library_cap
        )
        endpoint_semaphore = self.coordinator.endpoint_semaphore(
            self.endpoint.id, endpoint_cap
        )

        groups = self._group_operations(operations, reverse=False)
        await asyncio.gather(
            *(
                self._run_group(group, library_semaphore, endpoint_semaphore)
                for group in groups
            )
        )
        await self._finalize_apply(changeset_id)

    async def undo(
        self, changeset_id: str, op_ids: Sequence[str] | None = None
    ) -> None:
        operations = await self._load_operations(
            changeset_id,
            statuses=[OpStatus.APPLIED.value],
            op_ids=op_ids,
        )
        if not operations:
            return
        capabilities = await self.adapter.capabilities(refresh=False)
        endpoint_cap = max(1, int(capabilities.concurrency_limit))
        library_cap = max(1, min(self.library.write_concurrency, endpoint_cap))
        library_semaphore = self.coordinator.library_semaphore(
            self.library.id, library_cap
        )
        endpoint_semaphore = self.coordinator.endpoint_semaphore(
            self.endpoint.id, endpoint_cap
        )
        groups = self._group_operations(operations, reverse=True)
        await asyncio.gather(
            *(
                self._run_undo_group(group, library_semaphore, endpoint_semaphore)
                for group in groups
            )
        )
        await self._finalize_undo(changeset_id)

    async def _run_undo_group(
        self,
        operations: Sequence[ChangeOp],
        library_semaphore: asyncio.Semaphore,
        endpoint_semaphore: asyncio.Semaphore,
    ) -> None:
        async with library_semaphore:
            for operation in operations:
                async with endpoint_semaphore:
                    await self._undo_one(operation.id)

    async def _undo_one(self, operation_id: str) -> None:
        operation = await self._get_operation(operation_id)
        if operation is None or operation.status != OpStatus.APPLIED.value:
            return
        payload = dict(operation.payload_json or {})
        payload["action"] = "undo"
        operation.status = OpStatus.RUNNING.value
        operation.payload_json = payload
        await self._commit_operation(operation)
        try:
            await self._execute_inverse(operation)
        except Exception as exc:
            await self._mark_undo_failed(
                operation_id, str(exc) or exc.__class__.__name__
            )
            return
        await self._mark_undone(operation_id)

    async def _execute_inverse(self, operation: ChangeOp) -> None:
        inverse = operation.inverse_json or {}
        kind = inverse.get("kind")
        if kind == "none":
            return
        if kind == "move":
            source_path = inverse.get("source")
            target_path = inverse.get("target")
            if not isinstance(source_path, str) or not isinstance(target_path, str):
                raise ExecutionError("反向移动缺少路径")
            source = self._adapter_path(source_path)
            target = self._adapter_path(target_path)
            source_info = await self.adapter.stat(source)
            target_info = await self.adapter.stat(target)
            if source_info is None and target_info is not None:
                return
            if source_info is None:
                raise ExecutionError("待撤销的目标文件不存在")
            if target_info is not None:
                raise ExecutionError("撤销目标已存在")
            await self.adapter.move(source, target)
            return
        if kind == "rmdir":
            path = inverse.get("path")
            if not isinstance(path, str):
                raise ExecutionError("反向 mkdir 缺少路径")
            adapter_path = self._adapter_path(path)
            info = await self.adapter.stat(adapter_path)
            if info is None:
                return
            await self.adapter.rmdir(adapter_path)
            return
        if kind == "delete":
            path = inverse.get("path")
            if not isinstance(path, str):
                raise ExecutionError("反向写入缺少路径")
            adapter_path = self._adapter_path(path)
            info = await self.adapter.stat(adapter_path)
            if info is None:
                return
            expected_hash = inverse.get("sha256")
            if isinstance(expected_hash, str):
                current = await self.adapter.read_bytes(
                    adapter_path, BACKUP_LIMIT_BYTES
                )
                if hashlib.sha256(current).hexdigest() != expected_hash:
                    raise ExecutionError("文件已被外部修改，拒绝删除")
            await self.adapter.delete(adapter_path)
            return
        if kind == "restore_backup":
            backup_id = inverse.get("backup_id")
            target_path = inverse.get("target")
            if not isinstance(backup_id, str) or not isinstance(target_path, str):
                raise ExecutionError("恢复备份参数不完整")
            backup = await self.backup_store.get(backup_id)
            if backup is None:
                raise ExecutionError("备份不存在")
            await self.adapter.upload(
                Path(backup.backup_path),
                self._adapter_path(target_path),
                overwrite=True,
            )
            return
        raise ExecutionError(f"不支持的反向操作: {kind}")

    async def _mark_undone(self, operation_id: str) -> None:
        async with self.database.session_factory() as db:
            operation = await db.get(ChangeOp, operation_id)
            if operation is None:
                return
            operation.status = OpStatus.PENDING.value
            operation.inverse_json = None
            operation.applied_at = None
            operation.error = None
            payload = dict(operation.payload_json or {})
            payload.pop("action", None)
            operation.payload_json = payload
            await self._update_db_paths(db, operation, forward=False)
            await db.commit()

    async def _mark_undo_failed(self, operation_id: str, error: str) -> None:
        async with self.database.session_factory() as db:
            operation = await db.get(ChangeOp, operation_id)
            if operation is None:
                return
            operation.status = OpStatus.APPLIED.value
            operation.error = f"撤销失败: {error}"
            payload = dict(operation.payload_json or {})
            payload.pop("action", None)
            operation.payload_json = payload
            await db.commit()

    async def _finalize_undo(self, changeset_id: str) -> None:
        async with self.database.session_factory() as db:
            changeset = await db.get(ChangeSet, changeset_id)
            if changeset is None:
                return
            operations = list(
                await db.scalars(
                    select(ChangeOp).where(ChangeOp.changeset_id == changeset_id)
                )
            )
            applied = [op for op in operations if op.status == OpStatus.APPLIED.value]
            has_failed = any(
                op.status == OpStatus.FAILED.value for op in operations
            )
            if not applied and not has_failed:
                changeset.status = "undone"
            else:
                changeset.status = "partially_applied"
            changeset.undone_at = utc_now_iso()
            await db.commit()

    async def _run_group(
        self,
        operations: Sequence[ChangeOp],
        library_semaphore: asyncio.Semaphore,
        endpoint_semaphore: asyncio.Semaphore,
    ) -> None:
        async with library_semaphore:
            for operation in operations:
                async with endpoint_semaphore:
                    await self._apply_one(operation.id)

    async def _apply_one(self, operation_id: str) -> None:
        operation = await self._get_operation(operation_id)
        if operation is None or operation.status not in (
            OpStatus.PENDING.value,
            OpStatus.RUNNING.value,
        ):
            return
        payload = dict(operation.payload_json or {})
        payload["action"] = "apply"
        operation.status = OpStatus.RUNNING.value
        operation.error = None
        operation.payload_json = payload
        await self._commit_operation(operation)

        try:
            result = await self._execute_apply(operation)
        except Exception as exc:
            await self._mark_failed(operation_id, str(exc) or exc.__class__.__name__)
            return
        await self._mark_applied(operation_id, result.inverse)

    async def _execute_apply(self, operation: ChangeOp) -> ApplyResult:
        payload = operation.payload_json or {}
        capabilities = await self.adapter.capabilities(refresh=False)
        target_path = operation.target_path
        if target_path is None:
            raise ExecutionError("缺少目标路径")
        target = self._adapter_path(target_path)

        if operation.kind == OpKind.MKDIR.value:
            if not capabilities.mkdir:
                raise ExecutionError("端点不支持 mkdir")
            info = await self.adapter.stat(target)
            if info is not None:
                return ApplyResult(inverse={"kind": "rmdir", "path": target_path})
            await self.adapter.mkdir(target)
            return ApplyResult(inverse={"kind": "rmdir", "path": target_path})

        if operation.kind in (OpKind.RENAME.value, OpKind.MOVE.value):
            if operation.source_path is None:
                raise ExecutionError("缺少源路径")
            source = self._adapter_path(operation.source_path)
            required = (
                capabilities.move
                if operation.kind == OpKind.MOVE.value
                else capabilities.rename
            )
            if not required:
                raise ExecutionError(f"端点不支持 {operation.kind}")
            source_info = await self.adapter.stat(source)
            target_info = await self.adapter.stat(target)
            inverse = {
                "kind": "move",
                "source": target_path,
                "target": operation.source_path,
            }
            if target_info is not None and source_info is None:
                return ApplyResult(inverse=inverse)
            if source_info is None:
                raise ExecutionError("源文件不存在")
            if target_info is not None:
                raise ExecutionError("目标路径已存在")
            if (
                payload.get("source_size") is not None
                and source_info.size != payload["source_size"]
            ):
                raise ExecutionError("源文件大小已变化")
            if (
                payload.get("source_mtime_ms") is not None
                and source_info.mtime_ms is not None
                and source_info.mtime_ms != payload["source_mtime_ms"]
            ):
                raise ExecutionError("源文件修改时间已变化")
            if operation.kind == OpKind.MOVE.value:
                await self.adapter.move(source, target)
            else:
                await self.adapter.rename(source, target)
            return ApplyResult(inverse=inverse)

        if operation.kind == OpKind.WRITE_TEXT.value:
            if not capabilities.write_text:
                raise ExecutionError("端点不支持 write_text")
            content = payload.get("content")
            if not isinstance(content, str):
                raise ExecutionError("write_text 缺少 content")
            existing = await self.adapter.stat(target)
            if existing is not None:
                current = await self.adapter.read_bytes(target, BACKUP_LIMIT_BYTES)
                if current == content.encode("utf-8"):
                    return ApplyResult(inverse={"kind": "none"})
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                await self.adapter.write_text(target, content, overwrite=True)
                return ApplyResult(
                    inverse={
                        "kind": "restore_backup",
                        "backup_id": backup.id,
                        "target": target_path,
                    }
                )
            await self.adapter.write_text(target, content)
            encoded = content.encode("utf-8")
            return ApplyResult(
                inverse={
                    "kind": "delete",
                    "path": target_path,
                    "size": len(encoded),
                    "sha256": hashlib.sha256(encoded).hexdigest(),
                }
            )

        if operation.kind == OpKind.UPLOAD.value:
            if not capabilities.upload:
                raise ExecutionError("端点不支持 upload")
            local_path = payload.get("local_path")
            if not isinstance(local_path, str):
                raise ExecutionError("upload 缺少 local_path")
            source_file = Path(local_path)
            source_size = (await asyncio.to_thread(source_file.stat)).st_size
            existing = await self.adapter.stat(target)
            if existing is not None and existing.size == source_size:
                return ApplyResult(inverse={"kind": "none"})
            if existing is not None:
                current = await self.adapter.read_bytes(target, BACKUP_LIMIT_BYTES)
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                await self.adapter.upload(source_file, target, overwrite=True)
                return ApplyResult(
                    inverse={
                        "kind": "restore_backup",
                        "backup_id": backup.id,
                        "target": target_path,
                    }
                )
            await self.adapter.upload(source_file, target)
            return ApplyResult(
                inverse={
                    "kind": "delete",
                    "path": target_path,
                    "size": source_size,
                }
            )

        raise ExecutionError(f"不支持的操作类型: {operation.kind}")

    async def _mark_applied(
        self, operation_id: str, inverse: dict[str, Any]
    ) -> None:
        async with self.database.session_factory() as db:
            operation = await db.get(ChangeOp, operation_id)
            if operation is None:
                return
            operation.status = OpStatus.APPLIED.value
            operation.inverse_json = inverse
            operation.applied_at = utc_now_iso()
            operation.error = None
            payload = dict(operation.payload_json or {})
            payload.pop("action", None)
            operation.payload_json = payload
            await self._update_db_paths(db, operation, forward=True)
            await db.commit()

    async def _mark_failed(self, operation_id: str, error: str) -> None:
        async with self.database.session_factory() as db:
            operation = await db.get(ChangeOp, operation_id)
            if operation is None:
                return
            operation.status = OpStatus.FAILED.value
            operation.error = error
            payload = dict(operation.payload_json or {})
            payload.pop("action", None)
            operation.payload_json = payload
            await db.commit()

    async def _update_db_paths(
        self, db: Any, operation: ChangeOp, *, forward: bool
    ) -> None:
        if operation.kind not in (
            OpKind.RENAME.value,
            OpKind.MOVE.value,
            OpKind.WRITE_TEXT.value,
            OpKind.UPLOAD.value,
        ):
            return
        if operation.source_path is None or operation.target_path is None:
            return
        old_path, new_path = (
            (operation.source_path, operation.target_path)
            if forward
            else (operation.target_path, operation.source_path)
        )
        payload = operation.payload_json or {}
        media_file: MediaFile | None = None
        file_id = payload.get("source_file_id")
        if isinstance(file_id, str):
            media_file = await db.get(MediaFile, file_id)
        if media_file is None and operation.item_id is not None:
            media_file = await db.scalar(
                select(MediaFile).where(
                    MediaFile.item_id == operation.item_id,
                    MediaFile.path == old_path,
                )
            )
        if media_file is not None and media_file.path == old_path:
            media_file.path = new_path

        if operation.role != "video" or operation.item_id is None:
            return
        item = await db.get(MediaItem, operation.item_id)
        if item is None:
            return
        if item.kind == ItemKind.MOVIE.value:
            item.source_path = _dirname(new_path)
        elif item.kind == ItemKind.EPISODE.value:
            item.source_path = new_path
            await self._update_parent_paths(db, item, new_path)
        if forward:
            item.status = "applied"
        else:
            previous = payload.get("item_status")
            item.status = previous if isinstance(previous, str) else "matched"

    async def _update_parent_paths(
        self, db: Any, item: MediaItem, file_path: str
    ) -> None:
        parent = await db.get(MediaItem, item.parent_id) if item.parent_id else None
        top: MediaItem | None = parent
        if parent is not None and parent.kind == ItemKind.SEASON.value:
            parent.source_path = _dirname(file_path)
            top = await db.get(MediaItem, parent.parent_id) if parent.parent_id else None
        if top is not None and top.kind == ItemKind.TV.value:
            top.source_path = _show_dir(file_path)

    async def _finalize_apply(self, changeset_id: str) -> None:
        async with self.database.session_factory() as db:
            changeset = await db.get(ChangeSet, changeset_id)
            if changeset is None:
                return
            operations = list(
                await db.scalars(
                    select(ChangeOp).where(ChangeOp.changeset_id == changeset_id)
                )
            )
            applied = sum(
                1 for op in operations if op.status == OpStatus.APPLIED.value
            )
            failed = sum(1 for op in operations if op.status == OpStatus.FAILED.value)
            waiting = sum(
                1
                for op in operations
                if op.status in (OpStatus.PENDING.value, OpStatus.RUNNING.value)
            )
            if failed:
                changeset.status = (
                    "failed" if applied == 0 and waiting == 0 else "partially_applied"
                )
            elif waiting:
                changeset.status = "partially_applied"
            else:
                changeset.status = "applied"
            changeset.applied_at = utc_now_iso()
            await db.commit()

    async def _get_operation(self, operation_id: str) -> ChangeOp | None:
        async with self.database.session_factory() as db:
            return await db.get(ChangeOp, operation_id)

    async def _commit_operation(self, operation: ChangeOp) -> None:
        async with self.database.session_factory() as db:
            await db.merge(operation)
            await db.commit()

    async def _load_operations(
        self,
        changeset_id: str,
        *,
        statuses: Iterable[str],
        op_ids: Sequence[str] | None,
    ) -> list[ChangeOp]:
        async with self.database.session_factory() as db:
            statement = select(ChangeOp).where(
                ChangeOp.changeset_id == changeset_id,
                ChangeOp.status.in_(list(statuses)),
            )
            if op_ids:
                statement = statement.where(ChangeOp.id.in_(list(op_ids)))
            return list(await db.scalars(statement))

    @staticmethod
    def _group_operations(
        operations: Sequence[ChangeOp], *, reverse: bool
    ) -> list[list[ChangeOp]]:
        groups: dict[str, list[ChangeOp]] = defaultdict(list)
        for operation in operations:
            groups[operation.item_id or operation.id].append(operation)
        result: list[list[ChangeOp]] = []
        for group in groups.values():
            ordered = sorted(
                group, key=lambda op: (KIND_ORDER.get(op.kind, 9), op.id)
            )
            if reverse:
                ordered.reverse()
            result.append(ordered)
        return result
