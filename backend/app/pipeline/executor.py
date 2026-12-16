"""Apply/undo executor for change sets.

Operations run as independent short transactions with CAS transitions.
Apply schedules operations in path dependency layers and runs each layer
concurrently under library/endpoint write semaphores.
"""

import asyncio
import hashlib
import os
import tempfile
from collections import defaultdict
from collections.abc import Iterable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import select, update

from app.adapters.base import (
    EndpointCapabilities,
    MediaEndpoint,
    build_endpoint_path,
    close_adapter,
)
from app.core.paths import InvalidPathError
from app.core.time import utc_now_iso
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database, retry_on_sqlite_busy
from app.domain.changeset import (
    DeleteInverse,
    InvalidInverseError,
    MkdirPayload,
    MoveInverse,
    MovePayload,
    NoneInverse,
    RestoreBackupInverse,
    RmdirInverse,
    TargetLocation,
    UploadPayload,
    WriteTextPayload,
    inverse_to_dict,
    parse_inverse,
    parse_payload,
)
from app.domain.digests import canonical_text_digest, text_content_matches
from app.domain.enums import ItemKind, OpKind, OpStatus
from app.domain.target import TargetContext, TargetKey, normalize_target_context
from app.pipeline import strm as strm_gen
from app.pipeline.execution.inverses import (
    build_delete_inverse,
    build_move_inverse,
    build_none_inverse,
    build_restore_backup_inverse,
    build_rmdir_inverse,
    target_location,
)
from app.pipeline.execution.scheduler import (
    DependencyError,
    OperationGraph,
    build_operation_graph,
    dependency_node,
)
from app.pipeline.execution.status import changeset_status_after_apply
from app.pipeline.parser import season_dir_index
from app.services import playback_service
from app.services.artifact_service import move_artifact, record_artifact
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
    content_sha256: str | None = None
    source_url: str | None = None
    written_size: int | None = None
    written_mtime_ms: int | None = None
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

    def _default_context(self) -> TargetContext:
        return TargetContext(self.endpoint.id, self.library.root_path)

    @staticmethod
    def _context_dict(value: Any) -> Any:
        if value is None:
            return None
        model_dump = getattr(value, "model_dump", None)
        if callable(model_dump):
            return model_dump()
        return value

    async def _resolve_location(
        self, context: Any, logical_path: str
    ) -> tuple[MediaEndpoint, str, TargetContext]:
        """Resolve a payload/inverse context into an adapter, path and context.

        Absent or malformed contexts fall back to the library endpoint and
        library root. A foreign ``{endpoint_id, root_path}`` builds (and
        caches) an adapter for that endpoint and composes the path from its
        root.
        """
        default = self._default_context()
        resolved = normalize_target_context(self._context_dict(context), default)
        if resolved.endpoint_id == self.endpoint.id:
            adapter = self.adapter
            endpoint_root = self.endpoint.root_path
        else:
            adapter = await self._target_adapter(resolved.endpoint_id)
            endpoint_root = self._target_roots[resolved.endpoint_id]
        adapter_path = build_endpoint_path(
            endpoint_root, resolved.root_path, logical_path
        )
        return adapter, adapter_path, resolved

    def _artifact_key(
        self, operation: ChangeOp, *, source: bool = False
    ) -> TargetKey | None:
        payload = operation.payload_json or {}
        raw_context = payload.get("source") if source else payload.get("target")
        if source and raw_context is None:
            raw_context = payload.get("target")
        context = normalize_target_context(raw_context, self._default_context())
        path = operation.source_path if source else operation.target_path
        if not isinstance(path, str) or not path:
            return None
        try:
            return TargetKey.build(context, path)
        except InvalidPathError:
            return None

    def _normalized_payload(self, operation: ChangeOp) -> Any:
        """Fill legacy defaults and validate the persisted payload."""
        raw = dict(operation.payload_json or {})
        if not isinstance(raw.get("target"), dict):
            raw["target"] = {
                "endpoint_id": self.endpoint.id,
                "root_path": self.library.root_path,
            }
        if operation.kind == OpKind.WRITE_TEXT.value and (
            not isinstance(raw.get("content_sha256"), str)
            or not raw.get("content_sha256")
        ):
            content = raw.get("content")
            if isinstance(content, str):
                raw["content_sha256"] = canonical_text_digest(content)
        try:
            return parse_payload(operation.kind, raw)
        except PydanticValidationError as exc:
            raise ExecutionError(f"操作负载不合法: {exc}") from exc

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
        all_operations = await self._load_changeset_operations(changeset_id)
        selected_filter = set(op_ids) if op_ids else None
        selected_ids = [
            operation.id
            for operation in all_operations
            if operation.status in (
                OpStatus.PENDING.value,
                OpStatus.RUNNING.value,
            )
            and (selected_filter is None or operation.id in selected_filter)
        ]
        if not selected_ids:
            return
        try:
            capabilities = await self.adapter.capabilities(refresh=False)
            self._capabilities[self.endpoint.id] = capabilities
            endpoint_cap = max(1, int(capabilities.concurrency_limit))
            library_cap = max(1, min(self.library.write_concurrency, endpoint_cap))
            library_semaphore = self.coordinator.library_semaphore(
                self.library.id, library_cap
            )
            operations_by_id = {
                operation.id: operation for operation in all_operations
            }
            default_context = self._default_context()
            try:
                nodes = [
                    dependency_node(operation, index, default_context)
                    for index, operation in enumerate(all_operations)
                ]
                graph = build_operation_graph(nodes)
            except DependencyError as exc:
                message = str(exc) or "操作依赖无法满足"
                for op_id in selected_ids:
                    await self._mark_failed(op_id, message)
                await self._finalize_apply(changeset_id)
                return
            await self._run_apply_layers(
                graph,
                set(selected_ids),
                operations_by_id,
                changeset_id,
                library_semaphore,
            )
            await self._finalize_apply(changeset_id)
        finally:
            await self._close_clients()

    async def _run_apply_layers(
        self,
        graph: OperationGraph,
        selected_ids: set[str],
        operations_by_id: dict[str, ChangeOp],
        changeset_id: str,
        library_semaphore: asyncio.Semaphore,
    ) -> None:
        for layer in graph.layers():
            statuses = await self._operation_statuses(changeset_id)
            runnable: list[str] = []
            for op_id in layer:
                if op_id not in selected_ids:
                    continue
                predecessors = graph.dependencies.get(op_id, frozenset())
                blocked = [
                    predecessor
                    for predecessor in predecessors
                    if statuses.get(predecessor)
                    not in (OpStatus.APPLIED.value, OpStatus.SKIPPED.value)
                ]
                if blocked:
                    await self._mark_failed(
                        op_id,
                        self._dependency_error(blocked, operations_by_id),
                    )
                    continue
                runnable.append(op_id)
            if runnable:
                await asyncio.gather(
                    *(
                        self._run_apply_node(
                            operations_by_id[op_id], library_semaphore
                        )
                        for op_id in runnable
                    )
                )

    @staticmethod
    def _dependency_error(
        blocked: Iterable[str], operations_by_id: dict[str, ChangeOp]
    ) -> str:
        details: list[str] = []
        for predecessor in sorted(blocked):
            operation = operations_by_id.get(predecessor)
            path = None
            if operation is not None:
                path = operation.target_path or operation.source_path
            details.append(
                f"{predecessor} ({path})" if path else predecessor
            )
        return f"依赖操作未就绪: {', '.join(details)}"

    async def _operation_statuses(self, changeset_id: str) -> dict[str, str]:
        async with self.database.session_factory() as db:
            rows = await db.execute(
                select(ChangeOp.id, ChangeOp.status).where(
                    ChangeOp.changeset_id == changeset_id
                )
            )
            return {op_id: status for op_id, status in rows.all()}

    def _operation_endpoint_ids(self, operation: ChangeOp) -> list[str]:
        payload = operation.payload_json or {}
        default = self._default_context()
        raw_target = payload.get("target")
        endpoint_ids = {
            normalize_target_context(raw_target, default).endpoint_id
        }
        if operation.kind in (OpKind.RENAME.value, OpKind.MOVE.value):
            raw_source = payload.get("source")
            if raw_source is None:
                raw_source = raw_target
            endpoint_ids.add(
                normalize_target_context(raw_source, default).endpoint_id
            )
        return sorted(endpoint_ids)

    async def _semaphore_for_endpoint(
        self, endpoint_id: str
    ) -> asyncio.Semaphore:
        if endpoint_id == self.endpoint.id:
            capabilities = self._capabilities.get(endpoint_id)
            capacity = (
                max(1, int(capabilities.concurrency_limit))
                if capabilities is not None
                else 16
            )
        else:
            try:
                adapter = await self._target_adapter(endpoint_id)
                capabilities = await self._capabilities_for(endpoint_id, adapter)
                capacity = max(1, int(capabilities.concurrency_limit))
            except Exception:
                capacity = 16
        return self.coordinator.endpoint_semaphore(endpoint_id, capacity)

    async def _run_apply_node(
        self,
        operation: ChangeOp,
        library_semaphore: asyncio.Semaphore,
    ) -> None:
        try:
            endpoint_ids = self._operation_endpoint_ids(operation)
        except Exception:
            endpoint_ids = [self.endpoint.id]
        semaphores = [
            await self._semaphore_for_endpoint(endpoint_id)
            for endpoint_id in endpoint_ids
        ]
        async with library_semaphore, AsyncExitStack() as stack:
            for semaphore in semaphores:
                await stack.enter_async_context(semaphore)
            await self._apply_one(operation.id)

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

    @staticmethod
    def _location_context(location: TargetLocation) -> dict[str, str]:
        return {
            "endpoint_id": location.endpoint_id,
            "root_path": location.root_path,
        }

    async def _execute_inverse(self, operation: ChangeOp) -> None:
        try:
            inverse = parse_inverse(operation.inverse_json)
        except InvalidInverseError as exc:
            raise ExecutionError("撤销记录无效") from exc
        if isinstance(inverse, NoneInverse):
            return
        if isinstance(inverse, MoveInverse):
            adapter, applied_target, applied_context = await self._resolve_location(
                self._location_context(inverse.original_target),
                inverse.original_target.path,
            )
            source_adapter, original_source, source_context = (
                await self._resolve_location(
                    self._location_context(inverse.original_source),
                    inverse.original_source.path,
                )
            )
            if (
                applied_context.endpoint_id != source_context.endpoint_id
                or adapter is not source_adapter
            ):
                raise ExecutionError("跨端点移动无法撤销")
            source_info = await adapter.stat(applied_target)
            target_info = await adapter.stat(original_source)
            if source_info is None and target_info is not None:
                return
            if source_info is None:
                raise ExecutionError("待撤销的目标文件不存在")
            if target_info is not None:
                raise ExecutionError("撤销目标已存在")
            await adapter.move(applied_target, original_source)
            return
        if isinstance(inverse, RmdirInverse):
            adapter, adapter_path, _ = await self._resolve_location(
                self._location_context(inverse.directory),
                inverse.directory.path,
            )
            info = await adapter.stat(adapter_path)
            if info is None:
                return
            await adapter.rmdir(adapter_path)
            return
        if isinstance(inverse, DeleteInverse):
            adapter, adapter_path, _ = await self._resolve_location(
                self._location_context(inverse.target), inverse.target.path
            )
            info = await adapter.stat(adapter_path)
            if info is None:
                return
            await adapter.delete(adapter_path)
            return
        if isinstance(inverse, RestoreBackupInverse):
            backup = await self.backup_store.get(inverse.backup_id)
            if backup is None:
                raise ExecutionError("备份不存在")
            backup_path = Path(backup.backup_path)
            try:
                backup_bytes = await asyncio.to_thread(backup_path.read_bytes)
            except OSError as exc:
                raise ExecutionError("备份不存在") from exc
            backup_hash = hashlib.sha256(backup_bytes).hexdigest()
            if backup_hash != inverse.backup_sha256:
                raise ExecutionError("备份文件已损坏")
            adapter, adapter_path, _ = await self._resolve_location(
                self._location_context(inverse.target), inverse.target.path
            )
            await adapter.upload(backup_path, adapter_path, overwrite=True)
            return
        raise ExecutionError("不支持的反向操作")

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

    async def _claim_apply(self, operation_id: str) -> ChangeOp | None:
        async def store() -> ChangeOp | None:
            async with self.database.session_factory() as db:
                operation = await db.get(ChangeOp, operation_id)
                if operation is None or operation.status not in (
                    OpStatus.PENDING.value,
                    OpStatus.RUNNING.value,
                ):
                    return None
                payload = dict(operation.payload_json or {})
                payload["action"] = "apply"
                result = await db.execute(
                    update(ChangeOp)
                    .where(
                        ChangeOp.id == operation_id,
                        ChangeOp.status.in_(
                            [
                                OpStatus.PENDING.value,
                                OpStatus.RUNNING.value,
                            ]
                        ),
                    )
                    .values(
                        status=OpStatus.RUNNING.value,
                        error=None,
                        payload_json=payload,
                    )
                )
                if getattr(result, "rowcount", 0) != 1:
                    await db.rollback()
                    return None
                await db.commit()
                return operation

        return await retry_on_sqlite_busy(store)

    async def _apply_one(self, operation_id: str) -> None:
        operation = await self._claim_apply(operation_id)
        if operation is None:
            return
        try:
            result = await self._execute_apply(operation)
        except Exception as exc:
            await self._mark_failed(operation_id, str(exc) or exc.__class__.__name__)
            return
        await self._mark_applied(operation_id, result)

    @staticmethod
    async def _file_sha256(path: Path) -> str:
        def compute() -> str:
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            return digest.hexdigest()

        return await asyncio.to_thread(compute)

    async def _execute_apply(self, operation: ChangeOp) -> ApplyResult:
        target_path = operation.target_path
        if not isinstance(target_path, str) or not target_path:
            raise ExecutionError("缺少目标路径")
        payload = self._normalized_payload(operation)

        if isinstance(payload, MkdirPayload):
            adapter, adapter_path, context = await self._resolve_location(
                payload.target, target_path
            )
            capabilities = await self._capabilities_for(
                context.endpoint_id, adapter
            )
            if not capabilities.mkdir:
                raise ExecutionError("端点不支持 mkdir")
            location = target_location(context, target_path)
            info = await adapter.stat(adapter_path)
            if info is not None:
                return ApplyResult(inverse=inverse_to_dict(build_none_inverse()))
            await adapter.mkdir(adapter_path)
            return ApplyResult(inverse=inverse_to_dict(build_rmdir_inverse(location)))

        if isinstance(payload, MovePayload):
            if operation.source_path is None:
                raise ExecutionError("缺少源路径")
            source_path = operation.source_path
            target_adapter, target_adapter_path, target_ctx = (
                await self._resolve_location(payload.target, target_path)
            )
            source_ref = (
                payload.source if payload.source is not None else payload.target
            )
            source_adapter, source_adapter_path, source_ctx = (
                await self._resolve_location(source_ref, source_path)
            )
            if (
                source_ctx.endpoint_id != target_ctx.endpoint_id
                or source_adapter is not target_adapter
            ):
                raise ExecutionError("不支持跨端点移动")
            capabilities = await self._capabilities_for(
                target_ctx.endpoint_id, target_adapter
            )
            required = (
                capabilities.move
                if operation.kind == OpKind.MOVE.value
                else capabilities.rename
            )
            if not required:
                raise ExecutionError(f"端点不支持 {operation.kind}")
            inverse = inverse_to_dict(
                build_move_inverse(
                    target_location(source_ctx, source_path),
                    target_location(target_ctx, target_path),
                )
            )
            source_info = await source_adapter.stat(source_adapter_path)
            target_info = await target_adapter.stat(target_adapter_path)
            if target_info is not None and source_info is None:
                return ApplyResult(inverse=inverse)
            if source_info is None:
                raise ExecutionError("源文件不存在")
            if target_info is not None:
                raise ExecutionError("目标路径已存在")
            if (
                payload.source_size is not None
                and source_info.size != payload.source_size
            ):
                raise ExecutionError("源文件大小已变化")
            if (
                payload.source_mtime_ms is not None
                and source_info.mtime_ms is not None
                and source_info.mtime_ms != payload.source_mtime_ms
            ):
                raise ExecutionError("源文件修改时间已变化")
            if operation.kind == OpKind.MOVE.value:
                await target_adapter.move(source_adapter_path, target_adapter_path)
            else:
                await target_adapter.rename(
                    source_adapter_path, target_adapter_path
                )
            return ApplyResult(inverse=inverse)

        if isinstance(payload, WriteTextPayload):
            adapter, adapter_path, context = await self._resolve_location(
                payload.target, target_path
            )
            capabilities = await self._capabilities_for(
                context.endpoint_id, adapter
            )
            if not capabilities.write_text:
                raise ExecutionError("端点不支持 write_text")
            location = target_location(context, target_path)
            existing = await adapter.stat(adapter_path)
            if existing is not None and operation.role == "strm":
                # An existing STRM is authoritative (see Planner.preflight).
                # Skip before resolving a direct URL so no provider request is
                # made for a file that will not be written.
                return ApplyResult(
                    inverse=inverse_to_dict(build_none_inverse()),
                    content_sha256=payload.content_sha256
                    or canonical_text_digest(payload.content),
                    written_size=existing.size,
                    written_mtime_ms=existing.mtime_ms,
                    payload_updates=self._written_target_state(existing),
                )
            content = payload.content
            if payload.url_strategy == "direct":
                content = await self._direct_strm_content(
                    {
                        "playback_endpoint_id": payload.playback_endpoint_id,
                        "playback_path": payload.playback_path,
                        "content_template": payload.content_template,
                    }
                )
            content_sha256 = canonical_text_digest(content)
            if existing is not None:
                if existing.size > BACKUP_LIMIT_BYTES:
                    raise ExecutionError("目标文件超过备份上限")
                current = await adapter.read_bytes(
                    adapter_path, BACKUP_LIMIT_BYTES
                )
                if text_content_matches(current, content):
                    return ApplyResult(
                        inverse=inverse_to_dict(build_none_inverse()),
                        content_sha256=content_sha256,
                        written_size=existing.size,
                        written_mtime_ms=existing.mtime_ms,
                        payload_updates=self._written_target_state(existing),
                    )
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                backup_sha256 = hashlib.sha256(current).hexdigest()
                await adapter.write_text(adapter_path, content, overwrite=True)
                written = await adapter.stat(adapter_path)
                return ApplyResult(
                    inverse=inverse_to_dict(
                        build_restore_backup_inverse(
                            location,
                            backup_id=backup.id,
                            backup_sha256=backup_sha256,
                        )
                    ),
                    content_sha256=content_sha256,
                    written_size=written.size if written is not None else None,
                    written_mtime_ms=(
                        written.mtime_ms if written is not None else None
                    ),
                    payload_updates=self._written_target_state(written),
                )
            await adapter.write_text(adapter_path, content)
            written = await adapter.stat(adapter_path)
            return ApplyResult(
                inverse=inverse_to_dict(
                    build_delete_inverse(location, written)
                ),
                content_sha256=content_sha256,
                written_size=written.size if written is not None else None,
                written_mtime_ms=written.mtime_ms if written is not None else None,
                payload_updates=self._written_target_state(written),
            )

        if isinstance(payload, UploadPayload):
            adapter, adapter_path, context = await self._resolve_location(
                payload.target, target_path
            )
            capabilities = await self._capabilities_for(
                context.endpoint_id, adapter
            )
            if not capabilities.upload:
                raise ExecutionError("端点不支持 upload")
            location = target_location(context, target_path)
            source_file: Path
            source_size: int
            if payload.source_url:
                source_file, source_size = await self._download_image(
                    payload.source_url
                )
            elif payload.local_path:
                source_file = Path(payload.local_path)
                try:
                    source_stat = await asyncio.to_thread(source_file.stat)
                except OSError as exc:
                    raise ExecutionError(
                        f"上传来源文件不可用: {exc}"
                    ) from exc
                source_size = source_stat.st_size
            else:
                raise ExecutionError("upload 缺少 source_url 或 local_path")
            source_sha256 = await self._file_sha256(source_file)
            source_url = (
                payload.source_url
                if isinstance(payload.source_url, str)
                else None
            )
            existing = await adapter.stat(adapter_path)
            if existing is not None:
                if existing.size > BACKUP_LIMIT_BYTES:
                    raise ExecutionError("目标文件超过备份上限")
                current = await adapter.read_bytes(
                    adapter_path, BACKUP_LIMIT_BYTES
                )
                if hashlib.sha256(current).hexdigest() == source_sha256:
                    return ApplyResult(
                        inverse=inverse_to_dict(build_none_inverse()),
                        content_sha256=source_sha256,
                        source_url=source_url,
                        written_size=existing.size,
                        written_mtime_ms=existing.mtime_ms,
                    )
                backup = await self.backup_store.create(
                    op_id=operation.id,
                    original_path=target_path,
                    data=current,
                )
                backup_sha256 = hashlib.sha256(current).hexdigest()
                await adapter.upload(source_file, adapter_path, overwrite=True)
                written = await adapter.stat(adapter_path)
                return ApplyResult(
                    inverse=inverse_to_dict(
                        build_restore_backup_inverse(
                            location,
                            backup_id=backup.id,
                            backup_sha256=backup_sha256,
                        )
                    ),
                    content_sha256=source_sha256,
                    source_url=source_url,
                    written_size=(
                        written.size if written is not None else source_size
                    ),
                    written_mtime_ms=(
                        written.mtime_ms if written is not None else None
                    ),
                )
            await adapter.upload(source_file, adapter_path)
            written = await adapter.stat(adapter_path)
            return ApplyResult(
                inverse=inverse_to_dict(
                    build_delete_inverse(location, written)
                ),
                content_sha256=source_sha256,
                source_url=source_url,
                written_size=written.size if written is not None else source_size,
                written_mtime_ms=written.mtime_ms if written is not None else None,
            )

        raise ExecutionError(f"不支持的操作类型: {operation.kind}")

    @staticmethod
    def _written_target_state(info: Any) -> dict[str, Any]:
        """Post-write size/mtime, recorded so preflight can skip without reading."""
        if info is None:
            return {"written_size": None, "written_mtime_ms": None}
        return {"written_size": info.size, "written_mtime_ms": info.mtime_ms}

    async def _update_artifact(
        self, db: Any, operation: ChangeOp, result: ApplyResult
    ) -> None:
        if operation.kind in (OpKind.WRITE_TEXT.value, OpKind.UPLOAD.value):
            if result.content_sha256 is None:
                return
            key = self._artifact_key(operation)
            if key is None:
                return
            await record_artifact(
                db,
                key=key,
                content_sha256=result.content_sha256,
                source_url=(
                    result.source_url
                    if operation.kind == OpKind.UPLOAD.value
                    else None
                ),
                size=result.written_size,
                mtime_ms=result.written_mtime_ms,
                op_id=operation.id,
                changeset_id=operation.changeset_id,
            )
            return
        if operation.kind in (OpKind.RENAME.value, OpKind.MOVE.value):
            source_key = self._artifact_key(operation, source=True)
            target_key = self._artifact_key(operation)
            if source_key is not None and target_key is not None:
                await move_artifact(db, source_key, target_key)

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
                if result.content_sha256 is not None:
                    operation.content_sha256 = result.content_sha256
                payload = dict(operation.payload_json or {})
                payload.pop("action", None)
                if result.payload_updates:
                    payload.update(result.payload_updates)
                operation.payload_json = payload
                await self._update_artifact(db, operation, result)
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
                changeset.status = changeset_status_after_apply(operations)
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

    async def _load_changeset_operations(
        self, changeset_id: str
    ) -> list[ChangeOp]:
        async with self.database.session_factory() as db:
            statement = (
                select(ChangeOp)
                .where(ChangeOp.changeset_id == changeset_id)
                .order_by(ChangeOp.created_at, ChangeOp.id)
            )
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
