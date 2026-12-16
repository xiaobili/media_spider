"""Batch preflight: artifact-based dedup, capability checks and failure cascades."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaEndpoint
from app.core.errors import AppError
from app.core.paths import InvalidPathError, normalize_logical_path
from app.db.models import Endpoint, Library, TargetArtifact
from app.domain.digests import canonical_text_digest
from app.domain.enums import OpKind
from app.domain.target import (
    TargetContext,
    TargetKey,
    normalize_target_context,
)
from app.domain.values import FileInfo
from app.pipeline.execution.scheduler import (
    DependencyError,
    build_operation_graph,
    dependency_node,
)
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services.artifact_service import load_artifacts

BACKUP_LIMIT_BYTES = 20 * 1024 * 1024
BACKUP_LIMIT_ERROR = "目标文件超过备份上限，无法安全覆盖"
DEPENDENCY_ERROR_PREFIX = "依赖操作未就绪: "
DIRECTORY_UNAVAILABLE_ERROR = "目录不可用"

_MOVE_KINDS = {OpKind.RENAME.value, OpKind.MOVE.value}


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _payload(operation: OperationDraft) -> Mapping[str, Any]:
    payload = operation.payload
    return payload if isinstance(payload, Mapping) else {}


def _normalize_path(path: str | None) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        return normalize_logical_path(path)
    except InvalidPathError:
        return None


def _error_message(exc: OSError | AppError) -> str:
    return exc.message if isinstance(exc, AppError) else str(exc)


def _unavailable_error(exc: OSError | AppError) -> str:
    return f"端点不可用: {_error_message(exc)}"


def _stat_matches_artifact(
    artifact: TargetArtifact, info: FileInfo | None
) -> bool:
    if artifact.size is None or info is None:
        return False
    if artifact.size != info.size:
        return False
    mtime_mismatch = (
        artifact.mtime_ms is not None
        and info.mtime_ms is not None
        and artifact.mtime_ms != info.mtime_ms
    )
    return not mtime_mismatch


class PreflightService:
    """Evaluate preflight rules against artifacts, capabilities and a snapshot.

    The service reuses the :class:`EndpointResolver` and :class:`DirectorySnapshot`
    produced by the planner so foreign adapters are never built twice per plan.
    The caller owns closing the resolver.
    """

    def __init__(
        self,
        db: AsyncSession,
        library: Library,
        endpoint: Endpoint,
        resolver: EndpointResolver,
        snapshot: DirectorySnapshot,
    ) -> None:
        self.db = db
        self.library = library
        self.endpoint = endpoint
        self.resolver = resolver
        self.snapshot = snapshot
        self.default_context = TargetContext(endpoint.id, library.root_path)

    async def preflight(
        self, operations: Sequence[OperationDraft]
    ) -> list[OperationDraft]:
        ordered = list(operations)
        if not ordered:
            return []

        resolved, resolve_errors = await self._resolve_contexts(ordered)
        artifacts = await self._load_artifacts(ordered)
        results = [
            await self._evaluate(
                operation, resolved, resolve_errors, artifacts
            )
            for operation in ordered
        ]
        return self._cascade_failures(results)

    # ------------------------------------------------------------------
    # Contexts and artifacts
    # ------------------------------------------------------------------

    def _target_context(self, operation: OperationDraft) -> TargetContext:
        payload = _payload(operation)
        return normalize_target_context(
            payload.get("target"), self.default_context
        )

    def _source_context(self, operation: OperationDraft) -> TargetContext:
        payload = _payload(operation)
        raw = payload.get("source")
        if raw is None:
            raw = payload.get("target")
        return normalize_target_context(raw, self.default_context)

    async def _resolve_contexts(
        self, operations: Sequence[OperationDraft]
    ) -> tuple[
        dict[
            TargetContext,
            tuple[MediaEndpoint, Endpoint, Any],
        ],
        dict[TargetContext, str],
    ]:
        contexts: dict[TargetContext, None] = {}
        for operation in operations:
            if operation.status != "pending":
                continue
            if operation.kind in _MOVE_KINDS:
                contexts.setdefault(self._source_context(operation), None)
            contexts.setdefault(self._target_context(operation), None)

        async def resolve_one(
            context: TargetContext,
        ) -> tuple[
            TargetContext,
            tuple[MediaEndpoint, Endpoint, Any] | None,
            str | None,
        ]:
            try:
                entry = await self.resolver.resolve(context)
            except (OSError, AppError) as exc:
                return context, None, _error_message(exc)
            return context, entry, None

        resolved: dict[TargetContext, tuple[MediaEndpoint, Endpoint, Any]] = {}
        errors: dict[TargetContext, str] = {}
        if contexts:
            for context, entry, error in await asyncio.gather(
                *(resolve_one(context) for context in contexts)
            ):
                if entry is not None:
                    resolved[context] = entry
                else:
                    errors[context] = error or "端点不可用"
        return resolved, errors

    async def _load_artifacts(
        self, operations: Sequence[OperationDraft]
    ) -> dict[TargetKey, TargetArtifact]:
        keys: list[TargetKey] = []
        for operation in operations:
            if operation.status != "pending":
                continue
            if operation.kind not in {
                OpKind.WRITE_TEXT.value,
                OpKind.UPLOAD.value,
            }:
                continue
            target_key = self._key_for(
                self._target_context(operation),
                operation.target_path,
            )
            if target_key is not None:
                keys.append(target_key)
        return await load_artifacts(self.db, keys)

    def _key_for(
        self, context: TargetContext, target_path: str | None
    ) -> TargetKey | None:
        normalized = _normalize_path(target_path)
        if normalized is None:
            return None
        try:
            return TargetKey.build(context, normalized)
        except InvalidPathError:
            return None

    # ------------------------------------------------------------------
    # Observation helpers
    # ------------------------------------------------------------------

    async def _observe_target_file(
        self,
        context: TargetContext,
        normalized_path: str,
        adapter: MediaEndpoint,
    ) -> tuple[bool, FileInfo | None, str | None]:
        """Return ``(exists, info, error)`` for a target file path."""
        parent = _dirname(normalized_path)
        if self.snapshot.entries(context, parent) is None:
            return False, None, DIRECTORY_UNAVAILABLE_ERROR
        exists = self.snapshot.exists(context, normalized_path)
        if exists is False:
            return False, None, None
        if exists is True:
            info = self.snapshot.info(context, normalized_path)
            if info is not None:
                return True, info, None
        try:
            info = await adapter.stat(
                self.resolver.adapter_path(context, normalized_path)
            )
        except (OSError, AppError) as exc:
            return False, None, _unavailable_error(exc)
        if info is None:
            return False, None, None
        return True, info, None

    def _mkdir_exists(
        self, context: TargetContext, normalized_path: str
    ) -> bool | None:
        """Return directory existence; ``None`` when its listing is unavailable."""
        if self.snapshot.entries(context, normalized_path) is None:
            return None
        return bool(self.snapshot.exists(context, normalized_path))

    async def _observe_source(
        self,
        context: TargetContext,
        normalized_path: str,
        adapter: MediaEndpoint,
    ) -> tuple[FileInfo | None, str | None]:
        """Return ``(info, error)``; both None means the source is missing."""
        parent = _dirname(normalized_path)
        entries = self.snapshot.entries(context, parent)
        if entries is not None:
            exists = self.snapshot.exists(context, normalized_path)
            if exists is False:
                return None, None
            if exists is True:
                info = self.snapshot.info(context, normalized_path)
                if info is not None:
                    return info, None
        try:
            info = await adapter.stat(
                self.resolver.adapter_path(context, normalized_path)
            )
        except (OSError, AppError) as exc:
            return None, _unavailable_error(exc)
        return info, None

    # ------------------------------------------------------------------
    # Per-operation evaluation
    # ------------------------------------------------------------------

    async def _evaluate(
        self,
        operation: OperationDraft,
        resolved: Mapping[TargetContext, tuple[MediaEndpoint, Endpoint, Any]],
        resolve_errors: Mapping[TargetContext, str],
        artifacts: Mapping[TargetKey, TargetArtifact],
    ) -> OperationDraft:
        if operation.status != "pending":
            return operation

        payload = _payload(operation)
        if operation.target_path is None:
            return replace(
                operation, status="failed", error="缺少目标路径"
            )
        normalized_target = _normalize_path(operation.target_path)
        if normalized_target is None:
            return replace(
                operation, status="failed", error="目标路径不合法"
            )

        target_context = self._target_context(operation)
        target_entry = resolved.get(target_context)
        if target_entry is None:
            message = resolve_errors.get(target_context, "端点不可用")
            return replace(
                operation,
                status="failed",
                error=f"目标端点不可用: {message}",
            )
        adapter, _target_endpoint, capabilities = target_entry

        if operation.kind == OpKind.MKDIR.value:
            return self._evaluate_mkdir(
                operation, target_context, normalized_target, capabilities
            )
        if operation.kind == OpKind.WRITE_TEXT.value:
            return await self._evaluate_write_text(
                operation,
                payload,
                target_context,
                normalized_target,
                adapter,
                capabilities,
                artifacts,
            )
        if operation.kind == OpKind.UPLOAD.value:
            return await self._evaluate_upload(
                operation,
                payload,
                target_context,
                normalized_target,
                adapter,
                capabilities,
                artifacts,
            )
        if operation.kind in _MOVE_KINDS:
            return await self._evaluate_move(
                operation,
                payload,
                target_context,
                normalized_target,
                adapter,
                capabilities,
                resolved,
                resolve_errors,
            )
        return replace(
            operation,
            status="failed",
            error=f"不支持的操作类型: {operation.kind}",
        )

    def _evaluate_mkdir(
        self,
        operation: OperationDraft,
        context: TargetContext,
        normalized_target: str,
        capabilities: Any,
    ) -> OperationDraft:
        exists = self._mkdir_exists(context, normalized_target)
        if exists is None:
            return replace(
                operation,
                status="failed",
                error=DIRECTORY_UNAVAILABLE_ERROR,
            )
        if exists:
            return replace(operation, status="skipped", error=None)
        if not capabilities.mkdir:
            return replace(
                operation, status="failed", error="端点不支持 mkdir"
            )
        return replace(operation, status="pending", error=None)

    async def _evaluate_write_text(
        self,
        operation: OperationDraft,
        payload: Mapping[str, Any],
        context: TargetContext,
        normalized_target: str,
        adapter: MediaEndpoint,
        capabilities: Any,
        artifacts: Mapping[TargetKey, TargetArtifact],
    ) -> OperationDraft:
        if not capabilities.write_text:
            return replace(
                operation, status="failed", error="端点不支持 write_text"
            )
        content = payload.get("content")
        if not isinstance(content, str):
            return replace(
                operation, status="failed", error="write_text 缺少 content"
            )
        planned_sha = canonical_text_digest(content)
        operation = replace(operation, content_sha256=planned_sha)

        exists, info, error = await self._observe_target_file(
            context, normalized_target, adapter
        )
        if error is not None:
            return replace(operation, status="failed", error=error)
        if not exists:
            return replace(operation, status="pending", error=None)
        if operation.role == "strm":
            return replace(operation, status="skipped", error=None)
        if payload.get("url_strategy") == "direct":
            if info is not None and info.size > BACKUP_LIMIT_BYTES:
                return replace(
                    operation,
                    status="failed",
                    error=BACKUP_LIMIT_ERROR,
                )
            return replace(operation, status="pending", error=None)

        key = self._key_for(context, normalized_target)
        artifact = artifacts.get(key) if key is not None else None
        if (
            artifact is not None
            and artifact.content_sha256 == planned_sha
            and _stat_matches_artifact(artifact, info)
        ):
            return replace(operation, status="skipped", error=None)
        if info is not None and info.size > BACKUP_LIMIT_BYTES:
            return replace(
                operation, status="failed", error=BACKUP_LIMIT_ERROR
            )
        return replace(operation, status="pending", error=None)

    async def _evaluate_upload(
        self,
        operation: OperationDraft,
        payload: Mapping[str, Any],
        context: TargetContext,
        normalized_target: str,
        adapter: MediaEndpoint,
        capabilities: Any,
        artifacts: Mapping[TargetKey, TargetArtifact],
    ) -> OperationDraft:
        if not capabilities.upload:
            return replace(
                operation, status="failed", error="端点不支持 upload"
            )
        exists, info, error = await self._observe_target_file(
            context, normalized_target, adapter
        )
        if error is not None:
            return replace(operation, status="failed", error=error)
        if not exists:
            return replace(operation, status="pending", error=None)

        source_url = payload.get("source_url")
        key = self._key_for(context, normalized_target)
        artifact = artifacts.get(key) if key is not None else None
        if (
            artifact is not None
            and isinstance(source_url, str)
            and source_url
            and artifact.source_url == source_url
            and _stat_matches_artifact(artifact, info)
        ):
            return replace(operation, status="skipped", error=None)
        if info is not None and info.size > BACKUP_LIMIT_BYTES:
            return replace(
                operation, status="failed", error=BACKUP_LIMIT_ERROR
            )
        return replace(operation, status="pending", error=None)

    async def _evaluate_move(
        self,
        operation: OperationDraft,
        payload: Mapping[str, Any],
        target_context: TargetContext,
        normalized_target: str,
        adapter: MediaEndpoint,
        capabilities: Any,
        resolved: Mapping[TargetContext, tuple[MediaEndpoint, Endpoint, Any]],
        resolve_errors: Mapping[TargetContext, str],
    ) -> OperationDraft:
        if operation.source_path is None:
            return replace(
                operation, status="failed", error="缺少源路径"
            )
        required = (
            capabilities.move
            if operation.kind == OpKind.MOVE.value
            else capabilities.rename
        )
        if not required:
            return replace(
                operation,
                status="failed",
                error=f"端点不支持 {operation.kind}",
            )
        source_context = self._source_context(operation)
        source_entry = resolved.get(source_context)
        if source_entry is None:
            message = resolve_errors.get(source_context, "端点不可用")
            return replace(
                operation,
                status="failed",
                error=f"端点不可用: {message}",
            )
        source_adapter, _source_endpoint, _source_caps = source_entry
        normalized_source = _normalize_path(operation.source_path)
        if normalized_source is None:
            return replace(
                operation, status="failed", error="源路径不合法"
            )
        source_info, source_error = await self._observe_source(
            source_context, normalized_source, source_adapter
        )
        if source_error is not None:
            return replace(
                operation, status="failed", error=source_error
            )
        if source_info is None:
            return replace(
                operation, status="failed", error="源文件不存在"
            )
        source_size = (
            operation.source_size
            if operation.source_size is not None
            else payload.get("source_size")
        )
        if isinstance(source_size, int) and source_info.size != source_size:
            return replace(
                operation, status="failed", error="源文件大小已变化"
            )
        source_mtime = (
            operation.source_mtime_ms
            if operation.source_mtime_ms is not None
            else payload.get("source_mtime_ms")
        )
        if (
            isinstance(source_mtime, int)
            and source_info.mtime_ms is not None
            and source_info.mtime_ms != source_mtime
        ):
            return replace(
                operation, status="failed", error="源文件修改时间已变化"
            )
        if normalized_source == normalized_target:
            return replace(operation, status="skipped", error=None)

        exists, _info, error = await self._observe_target_file(
            target_context, normalized_target, adapter
        )
        if error is not None:
            return replace(operation, status="failed", error=error)
        if exists:
            return replace(
                operation, status="failed", error="目标路径已存在"
            )
        return replace(operation, status="pending", error=None)

    # ------------------------------------------------------------------
    # Dependency cascade
    # ------------------------------------------------------------------

    def _cascade_failures(
        self, results: list[OperationDraft]
    ) -> list[OperationDraft]:
        nodes = [
            dependency_node(operation, index, self.default_context)
            for index, operation in enumerate(results)
        ]
        try:
            graph = build_operation_graph(nodes)
        except DependencyError as exc:
            broken = set(exc.operation_ids)
            return [
                replace(
                    operation,
                    status="failed",
                    error=f"操作依赖无法满足: {nodes[index].id}",
                )
                if operation.status == "pending" and nodes[index].id in broken
                else operation
                for index, operation in enumerate(results)
            ]

        id_to_index = {node.id: index for index, node in enumerate(nodes)}
        status_by_id = {
            node.id: results[index].status
            for index, node in enumerate(nodes)
        }
        cascaded = list(results)
        for layer in graph.layers():
            for op_id in layer:
                index = id_to_index[op_id]
                operation = cascaded[index]
                if operation.status != "pending":
                    continue
                failed_predecessors = sorted(
                    (
                        predecessor
                        for predecessor in graph.dependencies[op_id]
                        if status_by_id.get(predecessor) == "failed"
                    ),
                    key=lambda predecessor: id_to_index[predecessor],
                )
                if not failed_predecessors:
                    continue
                predecessor_id = failed_predecessors[0]
                predecessor = cascaded[id_to_index[predecessor_id]]
                label = predecessor_id
                if predecessor.target_path:
                    label = f"{predecessor_id} ({predecessor.target_path})"
                cascaded[index] = replace(
                    operation,
                    status="failed",
                    error=f"{DEPENDENCY_ERROR_PREFIX}{label}",
                )
                status_by_id[op_id] = "failed"
        return cascaded


__all__ = [
    "BACKUP_LIMIT_BYTES",
    "BACKUP_LIMIT_ERROR",
    "PreflightService",
]
