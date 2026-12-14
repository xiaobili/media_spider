"""Apply/undo executor for change sets.

Operations run as independent short transactions with CAS transitions.
Items are grouped and executed concurrently under library/endpoint write
semaphores; operations inside one item keep their planned order.
"""

import asyncio
import hashlib
import os
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.adapters.base import (
    EndpointCapabilities,
    MediaEndpoint,
    build_endpoint_path,
    close_adapter,
)
from app.core.time import utc_now_iso
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database, retry_on_sqlite_busy
from app.domain.enums import ItemKind, OpKind, OpStatus
from app.pipeline import nfo as nfo_gen
from app.pipeline import strm as strm_gen
from app.pipeline.parser import season_dir_index
from app.services import playback_service
from app.services.backup_service import BackupStore
from app.services.endpoint_service import build_adapter

BACKUP_LIMIT_BYTES = 20 * 1024 * 1024
DOWNLOAD_LIMIT_BYTES = 20 * 1024 * 1024
IMAGE_DOWNLOAD_ATTEMPTS = 3
IMAGE_RETRY_STATUSES = {429, 500, 502, 503, 504}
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
    payload_updates: dict[str, Any] | None = None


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
        self._target_adapters: dict[str, MediaEndpoint] = {}
        self._target_roots: dict[str, str] = {}
        self._target_adapters_lock = asyncio.Lock()
        self._capabilities: dict[str, EndpointCapabilities] = {}
        self._image_client: httpx.AsyncClient | None = None
        self._image_cache: dict[str, tuple[Path, int]] = {}
        self._image_locks: dict[str, asyncio.Lock] = {}

    def _adapter_path(self, logical_path: str) -> str:
        return build_endpoint_path(
            self.endpoint.root_path, self.library.root_path, logical_path
        )

    async def _resolve_target(
        self, target: Any, logical_path: str
    ) -> tuple[MediaEndpoint, str]:
        """Resolve a payload/inverse ``target`` into an adapter + adapter path.

        Absent target (or one pointing at the library endpoint) keeps the
        existing behavior: the library adapter and ``self._adapter_path``.
        A foreign ``{endpoint_id, root_path}`` builds (and caches) an adapter
        for that endpoint and composes the path from the target root.
        """
        context = target if isinstance(target, dict) else None
        endpoint_id = context.get("endpoint_id") if context else None
        root_path = context.get("root_path") if context else None
        if not isinstance(endpoint_id, str) or not isinstance(root_path, str):
            return self.adapter, self._adapter_path(logical_path)
        if endpoint_id == self.endpoint.id:
            if root_path == self.library.root_path:
                return self.adapter, self._adapter_path(logical_path)
            return self.adapter, build_endpoint_path(
                self.endpoint.root_path, root_path, logical_path
            )
        adapter = await self._target_adapter(endpoint_id)
        return (
            adapter,
            build_endpoint_path(
                self._target_roots[endpoint_id], root_path, logical_path
            ),
        )

    async def _target_adapter(self, endpoint_id: str) -> MediaEndpoint:
        adapter = self._target_adapters.get(endpoint_id)
        if adapter is not None:
            return adapter
        async with self._target_adapters_lock:
            adapter = self._target_adapters.get(endpoint_id)
            if adapter is not None:
                return adapter
            async with self.database.session_factory() as db:
                endpoint = await db.get(Endpoint, endpoint_id)
            if endpoint is None:
                raise ExecutionError(f"目标端点不存在: {endpoint_id}")
            if not endpoint.enabled:
                raise ExecutionError(f"目标端点已禁用: {endpoint_id}")
            adapter = build_adapter(endpoint)
            self._target_adapters[endpoint_id] = adapter
            self._target_roots[endpoint_id] = endpoint.root_path
            return adapter

    async def _close_target_adapters(self) -> None:
        adapters = list(self._target_adapters.values())
        self._target_adapters.clear()
        self._target_roots.clear()
        self._capabilities.clear()
        for adapter in adapters:
            await close_adapter(adapter)

    async def _close_clients(self) -> None:
        await self._close_target_adapters()
        await self._close_image_client()

    async def _capabilities_for(
        self, endpoint_id: str, adapter: MediaEndpoint
    ) -> EndpointCapabilities:
        """Capabilities of one endpoint, fetched once per apply run.

        ``OpenListEndpoint.capabilities`` performs a live ``fs/list`` request,
        so asking per operation adds one round trip to every write.
        """
        capabilities = self._capabilities.get(endpoint_id)
        if capabilities is None:
            capabilities = await adapter.capabilities(refresh=False)
            self._capabilities[endpoint_id] = capabilities
        return capabilities

    @staticmethod
    def _with_target(
        inverse: dict[str, Any], target_context: dict[str, Any] | None
    ) -> dict[str, Any]:
        if target_context is not None:
            inverse["target"] = target_context
        return inverse

    def _rmdir_inverse(
        self, path: str, target_context: dict[str, Any] | None
    ) -> dict[str, Any]:
        return self._with_target({"kind": "rmdir", "path": path}, target_context)

    def _delete_inverse(
        self,
        path: str,
        target_context: dict[str, Any] | None,
        *,
        size: int,
        sha256: str | None = None,
    ) -> dict[str, Any]:
        inverse: dict[str, Any] = {"kind": "delete", "path": path, "size": size}
        if sha256 is not None:
            inverse["sha256"] = sha256
        return self._with_target(inverse, target_context)

    def _restore_backup_inverse(
        self, backup_id: str, path: str, target_context: dict[str, Any] | None
    ) -> dict[str, Any]:
        return self._with_target(
            {"kind": "restore_backup", "backup_id": backup_id, "path": path},
            target_context,
        )

    async def _download_image(self, source_url: str) -> tuple[Path, int]:
        """Download a poster once per run, retrying transient failures."""
        cached = self._image_cache.get(source_url)
        if cached is not None and cached[0].exists():
            return cached
        lock = self._image_locks.setdefault(source_url, asyncio.Lock())
        async with lock:
            cached = self._image_cache.get(source_url)
            if cached is not None and cached[0].exists():
                return cached
            result = await self._download_image_once(source_url)
            self._image_cache[source_url] = result
            return result

    async def _download_image_once(self, source_url: str) -> tuple[Path, int]:
        client = self._image_client
        if client is None:
            client = httpx.AsyncClient(
                follow_redirects=True,
                timeout=30.0,
                limits=httpx.Limits(
                    max_connections=8, max_keepalive_connections=8
                ),
            )
            self._image_client = client
        last_error = "未知错误"
        for attempt in range(IMAGE_DOWNLOAD_ATTEMPTS):
            descriptor, name = tempfile.mkstemp(
                prefix=".mediaspider-poster-", suffix=".img"
            )
            temp_path = Path(name)
            retry = False
            try:
                size = 0
                with os.fdopen(descriptor, "wb") as handle:
                    async with client.stream("GET", source_url) as response:
                        if response.status_code in IMAGE_RETRY_STATUSES:
                            retry = True
                            last_error = f"HTTP {response.status_code}"
                        elif response.status_code != 200:
                            raise ExecutionError(
                                f"海报下载失败: HTTP {response.status_code}"
                            )
                        else:
                            content_type = response.headers.get("content-type", "")
                            if not content_type.lower().startswith("image/"):
                                raise ExecutionError(
                                    f"海报不是图片: {content_type or '未知类型'}"
                                )
                            async for chunk in response.aiter_bytes(1024 * 1024):
                                size += len(chunk)
                                if size > DOWNLOAD_LIMIT_BYTES:
                                    raise ExecutionError("海报超过 20MB 上限")
                                handle.write(chunk)
                            return temp_path, size
            except httpx.TransportError as exc:
                retry = True
                last_error = str(exc) or exc.__class__.__name__
            except BaseException:
                await asyncio.to_thread(temp_path.unlink, missing_ok=True)
                raise
            await asyncio.to_thread(temp_path.unlink, missing_ok=True)
            if retry and attempt + 1 < IMAGE_DOWNLOAD_ATTEMPTS:
                await asyncio.sleep(0.5 * (2**attempt))
        raise ExecutionError(f"海报下载失败: {last_error}")

    async def _close_image_client(self) -> None:
        client = self._image_client
        self._image_client = None
        for path, _ in set(self._image_cache.values()):
            await asyncio.to_thread(path.unlink, missing_ok=True)
        self._image_cache.clear()
        self._image_locks.clear()
        if client is not None:
            await client.aclose()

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
        self._capabilities[self.endpoint.id] = capabilities
        endpoint_cap = max(1, int(capabilities.concurrency_limit))
        library_cap = max(1, min(self.library.write_concurrency, endpoint_cap))
        library_semaphore = self.coordinator.library_semaphore(
            self.library.id, library_cap
        )
        endpoint_semaphore = self.coordinator.endpoint_semaphore(
            self.endpoint.id, endpoint_cap
        )

        try:
            await self._run_mkdir_phase(
                operations, library_semaphore, endpoint_semaphore
            )
            groups = self._group_operations(
                [op for op in operations if op.kind != OpKind.MKDIR.value],
                reverse=False,
            )
            await asyncio.gather(
                *(
                    self._run_group(group, library_semaphore, endpoint_semaphore)
                    for group in groups
                )
            )
            await self._finalize_apply(changeset_id)
        finally:
            await self._close_clients()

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
        self._capabilities[self.endpoint.id] = capabilities
        endpoint_cap = max(1, int(capabilities.concurrency_limit))
        library_cap = max(1, min(self.library.write_concurrency, endpoint_cap))
        library_semaphore = self.coordinator.library_semaphore(
            self.library.id, library_cap
        )
        endpoint_semaphore = self.coordinator.endpoint_semaphore(
            self.endpoint.id, endpoint_cap
        )
        groups = self._group_operations(
            [op for op in operations if op.kind != OpKind.MKDIR.value],
            reverse=True,
        )
        try:
            await asyncio.gather(
                *(
                    self._run_undo_group(group, library_semaphore, endpoint_semaphore)
                    for group in groups
                )
            )
            await self._run_mkdir_phase(
                operations,
                library_semaphore,
                endpoint_semaphore,
                undo=True,
            )
            await self._finalize_undo(changeset_id)
        finally:
            await self._close_clients()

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
            adapter, adapter_path = await self._resolve_target(
                inverse.get("target"), path
            )
            info = await adapter.stat(adapter_path)
            if info is None:
                return
            await adapter.rmdir(adapter_path)
            return
        if kind == "delete":
            path = inverse.get("path")
            if not isinstance(path, str):
                raise ExecutionError("反向写入缺少路径")
            adapter, adapter_path = await self._resolve_target(
                inverse.get("target"), path
            )
            info = await adapter.stat(adapter_path)
            if info is None:
                return
            expected_hash = inverse.get("sha256")
            if isinstance(expected_hash, str):
                current = await adapter.read_bytes(
                    adapter_path, BACKUP_LIMIT_BYTES
                )
                if hashlib.sha256(current).hexdigest() != expected_hash:
                    raise ExecutionError("文件已被外部修改，拒绝删除")
            await adapter.delete(adapter_path)
            return
        if kind == "restore_backup":
            backup_id = inverse.get("backup_id")
            target_path = inverse.get("path")
            legacy_target = inverse.get("target")
            if not isinstance(target_path, str) and isinstance(legacy_target, str):
                target_path = legacy_target
            if not isinstance(backup_id, str) or not isinstance(target_path, str):
                raise ExecutionError("恢复备份参数不完整")
            backup = await self.backup_store.get(backup_id)
            if backup is None:
                raise ExecutionError("备份不存在")
            adapter, adapter_path = await self._resolve_target(
                inverse.get("target"), target_path
            )
            await adapter.upload(
                Path(backup.backup_path),
                adapter_path,
                overwrite=True,
            )
            return
        raise ExecutionError(f"不支持的反向操作: {kind}")

    async def _mark_undone(self, operation_id: str) -> None:
        async def store() -> None:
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

        await retry_on_sqlite_busy(store)

    async def _mark_undo_failed(self, operation_id: str, error: str) -> None:
        async def store() -> None:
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

        await retry_on_sqlite_busy(store)

    async def _finalize_undo(self, changeset_id: str) -> None:
        async def store() -> None:
            async with self.database.session_factory() as db:
                changeset = await db.get(ChangeSet, changeset_id)
                if changeset is None:
                    return
                operations = list(
                    await db.scalars(
                        select(ChangeOp).where(ChangeOp.changeset_id == changeset_id)
                    )
                )
                applied = [
                    op for op in operations if op.status == OpStatus.APPLIED.value
                ]
                has_failed = any(
                    op.status == OpStatus.FAILED.value for op in operations
                )
                if not applied and not has_failed:
                    changeset.status = "undone"
                else:
                    changeset.status = "partially_applied"
                stats = dict(changeset.stats_json or {})
                stats["selected"] = sum(
                    1 for op in operations if op.status == OpStatus.PENDING.value
                )
                changeset.stats_json = stats
                changeset.undone_at = utc_now_iso()
                await db.commit()

        await retry_on_sqlite_busy(store)

    async def _run_mkdir_phase(
        self,
        operations: Sequence[ChangeOp],
        library_semaphore: asyncio.Semaphore,
        endpoint_semaphore: asyncio.Semaphore,
        *,
        undo: bool = False,
    ) -> None:
        """Create parents before writes; remove children before parents on undo.

        Operations are grouped by path depth: every layer completes before the
        next one starts, so parents exist before children, while siblings in
        the same layer run concurrently under the write semaphores.
        """
        mkdir_ops = [op for op in operations if op.kind == OpKind.MKDIR.value]
        by_depth: dict[int, list[ChangeOp]] = {}
        for operation in mkdir_ops:
            depth = (operation.target_path or "").count("/")
            by_depth.setdefault(depth, []).append(operation)
        for depth in sorted(by_depth, reverse=undo):
            await asyncio.gather(
                *(
                    self._run_undo_group(
                        [operation], library_semaphore, endpoint_semaphore
                    )
                    if undo
                    else self._run_group(
                        [operation], library_semaphore, endpoint_semaphore
                    )
                    for operation in by_depth[depth]
                )
            )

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

    async def _direct_strm_content(self, payload: dict[str, Any]) -> str:
        """Resolve the provider URL for a ``direct`` STRM op at apply time."""
        endpoint_id = payload.get("playback_endpoint_id")
        path = payload.get("playback_path")
        if not isinstance(endpoint_id, str) or not isinstance(path, str):
            raise ExecutionError("direct STRM 缺少播放信息")
        async with self.database.session_factory() as db:
            url = await playback_service.resolve_playback_url(
                db, endpoint_id, path, prefer_direct=True
            )
        template = payload.get("content_template")
        return strm_gen.render_strm_content(
            url, template if isinstance(template, str) else None
        )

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
        await retry_on_sqlite_busy(lambda: self._commit_operation(operation))

        try:
            result = await self._execute_apply(operation)
        except Exception as exc:
            await self._mark_failed(operation_id, str(exc) or exc.__class__.__name__)
            return
        await self._mark_applied(operation_id, result)

    async def _execute_apply(self, operation: ChangeOp) -> ApplyResult:
        payload = operation.payload_json or {}
        target_path = operation.target_path
        if target_path is None:
            raise ExecutionError("缺少目标路径")
        target_context = payload.get("target") if isinstance(payload.get("target"), dict) else None
        target_endpoint_id = (
            target_context.get("endpoint_id")
            if isinstance(target_context, dict)
            else None
        )
        if not isinstance(target_endpoint_id, str):
            target_endpoint_id = self.endpoint.id
        adapter, target = await self._resolve_target(target_context, target_path)
        capabilities = await self._capabilities_for(target_endpoint_id, adapter)

        if operation.kind == OpKind.MKDIR.value:
            if not capabilities.mkdir:
                raise ExecutionError("端点不支持 mkdir")
            info = await adapter.stat(target)
            if info is not None:
                return ApplyResult(
                    inverse=self._rmdir_inverse(target_path, target_context)
                )
            await adapter.mkdir(target)
            return ApplyResult(
                inverse=self._rmdir_inverse(target_path, target_context)
            )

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
            target_info = await adapter.stat(target)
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
                await adapter.move(source, target)
            else:
                await adapter.rename(source, target)
            return ApplyResult(inverse=inverse)

        if operation.kind == OpKind.WRITE_TEXT.value:
            if not capabilities.write_text:
                raise ExecutionError("端点不支持 write_text")
            existing = await adapter.stat(target)
            if existing is not None and operation.role == "strm":
                # An existing STRM is authoritative (see Planner.preflight).
                # Skip before resolving a direct URL so no provider request is
                # made for a file that will not be written.
                return ApplyResult(
                    inverse={"kind": "none"},
                    payload_updates=self._written_target_state(existing),
                )
            content = payload.get("content")
            if not isinstance(content, str):
                raise ExecutionError("write_text 缺少 content")
            if payload.get("url_strategy") == "direct":
                content = await self._direct_strm_content(payload)
            if existing is not None:
                current = await adapter.read_bytes(target, BACKUP_LIMIT_BYTES)
                if nfo_gen.same_written_content(current, content):
                    return ApplyResult(
                        inverse={"kind": "none"},
                        payload_updates=self._written_target_state(existing),
                    )
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                await adapter.write_text(target, content, overwrite=True)
                written = await adapter.stat(target)
                return ApplyResult(
                    inverse=self._restore_backup_inverse(
                        backup.id, target_path, target_context
                    ),
                    payload_updates=self._written_target_state(written),
                )
            await adapter.write_text(target, content)
            encoded = content.encode("utf-8")
            written = await adapter.stat(target)
            return ApplyResult(
                inverse=self._delete_inverse(
                    target_path,
                    target_context,
                    size=len(encoded),
                    sha256=hashlib.sha256(encoded).hexdigest(),
                ),
                payload_updates=self._written_target_state(written),
            )

        if operation.kind == OpKind.UPLOAD.value:
            if not capabilities.upload:
                raise ExecutionError("端点不支持 upload")
            source_url = payload.get("source_url")
            local_path = payload.get("local_path")
            if isinstance(source_url, str):
                source_file, source_size = await self._download_image(source_url)
            elif isinstance(local_path, str):
                source_file = Path(local_path)
                source_size = (await asyncio.to_thread(source_file.stat)).st_size
            else:
                raise ExecutionError("upload 缺少 source_url 或 local_path")
            existing = await adapter.stat(target)
            if existing is not None and existing.size == source_size:
                return ApplyResult(inverse={"kind": "none"})
            if existing is not None:
                current = await adapter.read_bytes(target, BACKUP_LIMIT_BYTES)
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                await adapter.upload(source_file, target, overwrite=True)
                return ApplyResult(
                    inverse=self._restore_backup_inverse(
                        backup.id, target_path, target_context
                    )
                )
            await adapter.upload(source_file, target)
            return ApplyResult(
                inverse=self._delete_inverse(
                    target_path, target_context, size=source_size
                )
            )

        raise ExecutionError(f"不支持的操作类型: {operation.kind}")

    @staticmethod
    def _written_target_state(info: Any) -> dict[str, Any]:
        """Post-write size/mtime, recorded so preflight can skip without reading."""
        if info is None:
            return {"written_size": None, "written_mtime_ms": None}
        return {"written_size": info.size, "written_mtime_ms": info.mtime_ms}

    async def _mark_applied(
        self, operation_id: str, result: ApplyResult
    ) -> None:
        async def store() -> None:
            async with self.database.session_factory() as db:
                operation = await db.get(ChangeOp, operation_id)
                if operation is None:
                    return
                operation.status = OpStatus.APPLIED.value
                operation.inverse_json = result.inverse
                operation.applied_at = utc_now_iso()
                operation.error = None
                payload = dict(operation.payload_json or {})
                payload.pop("action", None)
                if result.payload_updates:
                    payload.update(result.payload_updates)
                operation.payload_json = payload
                await self._update_db_paths(db, operation, forward=True)
                await db.commit()

        await retry_on_sqlite_busy(store)

    async def _mark_failed(self, operation_id: str, error: str) -> None:
        async def store() -> None:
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

        await retry_on_sqlite_busy(store)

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
        show_dir = _show_dir(file_path)
        if parent is not None and parent.kind == ItemKind.SEASON.value:
            season_dir = _dirname(file_path)
            # A template without a season directory places episodes directly
            # under the show. The season then has no directory of its own, and
            # reusing the show path would violate the unique item path index.
            # Leave it in place; the next scan reconciles the flat hierarchy.
            if season_dir != show_dir:
                parent.source_path = season_dir
            top = await db.get(MediaItem, parent.parent_id) if parent.parent_id else None
        if top is not None and top.kind == ItemKind.TV.value:
            top.source_path = show_dir

    async def _finalize_apply(self, changeset_id: str) -> None:
        async def store() -> None:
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
                failed = sum(
                    1 for op in operations if op.status == OpStatus.FAILED.value
                )
                waiting = sum(
                    1
                    for op in operations
                    if op.status in (OpStatus.PENDING.value, OpStatus.RUNNING.value)
                )
                if failed:
                    changeset.status = (
                        "failed"
                        if applied == 0 and waiting == 0
                        else "partially_applied"
                    )
                elif waiting:
                    changeset.status = "partially_applied"
                else:
                    changeset.status = "applied"
                stats = dict(changeset.stats_json or {})
                stats["selected"] = sum(
                    1 for op in operations if op.status == OpStatus.PENDING.value
                )
                changeset.stats_json = stats
                changeset.applied_at = utc_now_iso()
                await db.commit()

        await retry_on_sqlite_busy(store)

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
