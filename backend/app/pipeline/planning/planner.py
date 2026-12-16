"""Planner orchestrator: snapshot, naming, metadata, directories and preflight."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaEndpoint, build_endpoint_path, close_adapter
from app.core.errors import AppError, ValidationError
from app.db.models import (
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
)
from app.domain.enums import MediaType, OpKind, OpStatus
from app.domain.target import TargetContext
from app.pipeline import nfo as nfo_gen
from app.pipeline.planning.directories import plan_directory_operations
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.ledger import TargetLedger
from app.pipeline.planning.metadata import (
    collect_metadata_directories,
    fail_unavailable_metadata_operations,
    plan_metadata_operations,
)
from app.pipeline.planning.models import OperationDraft, PlanDraft
from app.pipeline.planning.naming import (
    EXCLUDED_STATUSES,
    TOP_KINDS,
    NamedPlan,
    PlanInputs,
    collect_named_directories,
    plan_named_operations,
)
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services.endpoint_service import build_adapter

PREFLIGHT_CONCURRENCY = 8


@dataclass(frozen=True, slots=True)
class _AppliedWrite:
    """Content and post-write target state of the last applied write."""

    content: str
    size: int | None
    mtime_ms: int | None


def _unavailable_error(exc: OSError | AppError) -> str:
    message = exc.message if isinstance(exc, AppError) else str(exc)
    return f"端点不可用: {message}"


class Planner:
    def __init__(
        self,
        db: AsyncSession,
        library: Library,
        endpoint: Endpoint,
        adapter: MediaEndpoint,
        template: str,
        *,
        public_base_url: str | None = None,
    ) -> None:
        self.db = db
        self.library = library
        self.endpoint = endpoint
        self.adapter = adapter
        self.template = template
        self.public_base_url = public_base_url
        self.media_type = MediaType(library.media_type)

    def _adapter_path(self, logical_path: str) -> str:
        return build_endpoint_path(
            self.endpoint.root_path, self.library.root_path, logical_path
        )

    async def _load_inputs(
        self, item_ids: Sequence[str] | None
    ) -> PlanInputs:
        items = list(
            await self.db.scalars(
                select(MediaItem).where(MediaItem.library_id == self.library.id)
            )
        )
        files = list(
            await self.db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(
                    MediaItem.library_id == self.library.id,
                    MediaFile.missing_since.is_(None),
                )
            )
        )
        by_id = {item.id: item for item in items}
        if item_ids:
            plan_items: list[MediaItem] = []
            seen: set[str] = set()
            for item_id in item_ids:
                item = by_id.get(item_id)
                if item is None or item.library_id != self.library.id:
                    raise ValidationError("item_ids 包含不属于该媒体库的条目")
                if item.kind not in TOP_KINDS:
                    raise ValidationError("只能选择 movie / tv 条目")
                if item.status in EXCLUDED_STATUSES or item.id in seen:
                    continue
                seen.add(item.id)
                plan_items.append(item)
        else:
            plan_items = sorted(items, key=lambda item: item.source_path)
        by_parent: dict[str, list[MediaItem]] = {}
        for item in items:
            if item.parent_id:
                by_parent.setdefault(item.parent_id, []).append(item)
        files_by_item: dict[str, list[MediaFile]] = {}
        for media_file in files:
            files_by_item.setdefault(media_file.item_id, []).append(media_file)
        return PlanInputs(
            library=self.library,
            endpoint=self.endpoint,
            template=self.template,
            public_base_url=self.public_base_url,
            items=plan_items,
            files_by_item=files_by_item,
            by_id=by_id,
            by_parent=by_parent,
        )

    async def async_plan(
        self, item_ids: Sequence[str] | None
    ) -> tuple[PlanDraft, DirectorySnapshot, EndpointResolver]:
        inputs = await self._load_inputs(item_ids)
        default_context = TargetContext(self.endpoint.id, self.library.root_path)
        resolver = EndpointResolver(self.db, self.endpoint, self.adapter)
        try:
            dirs_by_context, logical_target_dirs = collect_named_directories(
                inputs, default_context
            )
            metadata_dirs = collect_metadata_directories(
                inputs,
                default_context,
                sorted(logical_target_dirs),
            )
            for context, directories in metadata_dirs.items():
                dirs_by_context.setdefault(context, set()).update(directories)
            snapshot = await DirectorySnapshot.preload(resolver, dirs_by_context)
            ledger = TargetLedger(default_context=default_context)
            named = plan_named_operations(
                inputs, snapshot, ledger, default_context
            )
            metadata_ops, foreign_owner, metadata_warnings = (
                plan_metadata_operations(inputs, named, ledger, default_context)
            )
            dir_owner = dict(named.dir_owner)
            for key, owner in foreign_owner.items():
                dir_owner.setdefault(key, owner)
            mkdir_ops, dir_skipped = plan_directory_operations(
                [*named.operations, *metadata_ops],
                snapshot,
                default_context,
                dir_owner,
            )
            metadata_ops = fail_unavailable_metadata_operations(
                metadata_ops, snapshot, default_context
            )
            warnings = [*named.warnings, *metadata_warnings]
            for warning in ledger.warnings():
                if warning not in warnings:
                    warnings.append(warning)
            draft = PlanDraft(
                operations=[*mkdir_ops, *named.operations, *metadata_ops],
                skipped_noop=named.skipped_noop + ledger.skipped_noop + dir_skipped,
                top_item_ids=named.top_item_ids,
                leaf_item_ids=named.leaf_item_ids,
                warnings=warnings,
            )
            return draft, snapshot, resolver
        except BaseException:
            await resolver.close()
            raise

    async def plan(self, item_ids: Sequence[str] | None) -> PlanDraft:
        draft, _snapshot, resolver = await self.async_plan(item_ids)
        try:
            return draft
        finally:
            await resolver.close()

    async def preflight(
        self, operations: Sequence[OperationDraft]
    ) -> list[OperationDraft]:
        try:
            source_capabilities = await self.adapter.capabilities(refresh=False)
        except (OSError, AppError) as exc:
            return [
                replace(op, status="failed", error=_unavailable_error(exc))
                for op in operations
            ]
        targets: dict[str, tuple[MediaEndpoint, Any, str]] = {}
        targets_lock = asyncio.Lock()
        upload_sources = await self._applied_upload_sources()
        written_contents = await self._applied_written_contents()
        semaphore = asyncio.Semaphore(PREFLIGHT_CONCURRENCY)

        async def check(op: OperationDraft) -> OperationDraft:
            async with semaphore:
                return await self._preflight_op(
                    op,
                    source_capabilities,
                    targets,
                    upload_sources,
                    written_contents,
                    targets_lock,
                )

        tasks = [asyncio.create_task(check(op)) for op in operations]
        try:
            return await asyncio.gather(*tasks)
        finally:
            # If one check raises, stop the rest before their adapters close.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for adapter, _, _ in targets.values():
                await close_adapter(adapter)

    async def _applied_upload_sources(self) -> dict[tuple[str, str], str]:
        """Provider image URLs of the last applied upload per target."""
        rows = (
            await self.db.execute(
                select(ChangeOp.target_path, ChangeOp.payload_json)
                .join(ChangeSet, ChangeSet.id == ChangeOp.changeset_id)
                .where(
                    ChangeSet.library_id == self.library.id,
                    ChangeOp.kind == OpKind.UPLOAD.value,
                    ChangeOp.status == OpStatus.APPLIED.value,
                )
                .order_by(ChangeOp.applied_at)
            )
        ).all()
        applied: dict[tuple[str, str], str] = {}
        for target_path, payload in rows:
            if not isinstance(target_path, str) or not isinstance(payload, dict):
                continue
            target = payload.get("target")
            endpoint_id = (
                target.get("endpoint_id") if isinstance(target, dict) else None
            )
            source_url = payload.get("source_url")
            if isinstance(endpoint_id, str) and isinstance(source_url, str):
                applied[(endpoint_id, target_path)] = source_url
        return applied

    async def _applied_written_contents(self) -> dict[tuple[str, str], _AppliedWrite]:
        """Content and post-write state of the last applied write per target."""
        rows = (
            await self.db.execute(
                select(ChangeOp.target_path, ChangeOp.payload_json)
                .join(ChangeSet, ChangeSet.id == ChangeOp.changeset_id)
                .where(
                    ChangeSet.library_id == self.library.id,
                    ChangeOp.kind == OpKind.WRITE_TEXT.value,
                    ChangeOp.status == OpStatus.APPLIED.value,
                )
                .order_by(ChangeOp.applied_at)
            )
        ).all()
        applied: dict[tuple[str, str], _AppliedWrite] = {}
        for target_path, payload in rows:
            if not isinstance(target_path, str) or not isinstance(payload, dict):
                continue
            target = payload.get("target")
            endpoint_id = (
                target.get("endpoint_id") if isinstance(target, dict) else None
            )
            if not isinstance(endpoint_id, str):
                endpoint_id = self.endpoint.id
            content = payload.get("content")
            if not isinstance(content, str):
                continue
            size = payload.get("written_size")
            mtime_ms = payload.get("written_mtime_ms")
            applied[(endpoint_id, target_path)] = _AppliedWrite(
                content=content,
                size=size if isinstance(size, int) else None,
                mtime_ms=mtime_ms if isinstance(mtime_ms, int) else None,
            )
        return applied

    async def _preflight_context(
        self,
        context: Any,
        logical_path: str,
        source_capabilities: Any,
        targets: dict[str, tuple[MediaEndpoint, Any, str]],
        targets_lock: asyncio.Lock,
    ) -> tuple[MediaEndpoint, Any, str]:
        """Resolve the adapter, capabilities and adapter path for a payload context."""
        endpoint_id = context.get("endpoint_id") if isinstance(context, dict) else None
        root_path = context.get("root_path") if isinstance(context, dict) else None

        if not isinstance(endpoint_id, str) or endpoint_id == self.endpoint.id:
            if isinstance(root_path, str) and root_path != self.library.root_path:
                path = build_endpoint_path(
                    self.endpoint.root_path, root_path, logical_path
                )
            else:
                path = self._adapter_path(logical_path)
            return self.adapter, source_capabilities, path

        cached = targets.get(endpoint_id)
        if cached is None:
            async with targets_lock:
                cached = targets.get(endpoint_id)
                if cached is None:
                    endpoint = await self.db.get(Endpoint, endpoint_id)
                    if endpoint is None or not endpoint.enabled:
                        raise ValidationError(
                            f"目标端点不存在或已禁用: {endpoint_id}"
                        )
                    adapter = build_adapter(endpoint)
                    capabilities = await adapter.capabilities(refresh=False)
                    cached = (adapter, capabilities, endpoint.root_path)
                    targets[endpoint_id] = cached
        adapter, capabilities, endpoint_root = cached
        target_root = root_path if isinstance(root_path, str) else "/"
        return (
            adapter,
            capabilities,
            build_endpoint_path(endpoint_root, target_root, logical_path),
        )

    async def _preflight_op(
        self,
        op: OperationDraft,
        source_capabilities: Any,
        targets: dict[str, tuple[MediaEndpoint, Any, str]],
        upload_sources: dict[tuple[str, str], str],
        written_contents: dict[tuple[str, str], _AppliedWrite],
        targets_lock: asyncio.Lock,
    ) -> OperationDraft:
        if op.status == "skipped":
            return op
        if op.target_path is None:
            return replace(op, status="failed", error="缺少目标路径")
        try:
            adapter, capabilities, adapter_path = await self._preflight_context(
                op.payload.get("target"),
                op.target_path,
                source_capabilities,
                targets,
                targets_lock,
            )
        except (OSError, AppError) as exc:
            message = exc.message if isinstance(exc, AppError) else str(exc)
            return replace(op, status="failed", error=f"目标端点不可用: {message}")

        if op.kind == OpKind.MKDIR.value:
            if not capabilities.mkdir:
                return replace(op, status="failed", error="端点不支持 mkdir")
            try:
                info = await adapter.stat(adapter_path)
            except (OSError, AppError) as exc:
                return replace(op, status="failed", error=_unavailable_error(exc))
            if info is not None:
                return replace(op, status="skipped", error=None)
            return op

        if op.kind in {OpKind.WRITE_TEXT.value, OpKind.UPLOAD.value}:
            capability = (
                capabilities.write_text
                if op.kind == OpKind.WRITE_TEXT.value
                else capabilities.upload
            )
            if not capability:
                return replace(op, status="failed", error=f"端点不支持 {op.kind}")
            if op.kind == OpKind.WRITE_TEXT.value:
                content = op.payload.get("content")
                if not isinstance(content, str):
                    return replace(op, status="failed", error="write_text 缺少 content")
                if op.role == "strm":
                    # Resolver tokens are re-encrypted on every plan and direct
                    # URLs are resolved at apply time, so STRM content can never
                    # be compared reliably. An existing STRM is authoritative:
                    # never queue it for rewriting.
                    try:
                        target_info = await adapter.stat(adapter_path)
                    except (OSError, AppError) as exc:
                        return replace(
                            op, status="failed", error=_unavailable_error(exc)
                        )
                    if target_info is not None:
                        return replace(op, status="skipped", error=None)
                    return op
                if op.payload.get("url_strategy") == "direct":
                    # The provider URL is resolved at apply time, so the planned
                    # placeholder never matches the file on disk. Inspecting it
                    # would cost a download and can never produce a skip.
                    return op
                try:
                    target_info = await adapter.stat(adapter_path)
                except (OSError, AppError) as exc:
                    return replace(op, status="failed", error=_unavailable_error(exc))
                if target_info is not None:
                    context = op.payload.get("target")
                    endpoint_id = (
                        context.get("endpoint_id")
                        if isinstance(context, dict)
                        else None
                    )
                    if not isinstance(endpoint_id, str):
                        endpoint_id = self.endpoint.id
                    recorded_write = written_contents.get(
                        (endpoint_id, op.target_path)
                    )
                    if (
                        recorded_write is not None
                        and nfo_gen.same_written_content(
                            recorded_write.content.encode(), content
                        )
                        and recorded_write.size is not None
                        and recorded_write.size == target_info.size
                        and recorded_write.mtime_ms is not None
                        and recorded_write.mtime_ms == target_info.mtime_ms
                    ):
                        return replace(op, status="skipped", error=None)
            if op.kind == OpKind.UPLOAD.value:
                context = op.payload.get("target")
                endpoint_id = (
                    context.get("endpoint_id") if isinstance(context, dict) else None
                )
                source_url = op.payload.get("source_url")
                recorded = (
                    upload_sources.get((endpoint_id, op.target_path))
                    if isinstance(endpoint_id, str)
                    else None
                )
                if isinstance(source_url, str) and recorded == source_url:
                    try:
                        target_info = await adapter.stat(adapter_path)
                    except (OSError, AppError) as exc:
                        return replace(
                            op, status="failed", error=_unavailable_error(exc)
                        )
                    if target_info is not None:
                        return replace(op, status="skipped", error=None)
            return op

        if op.source_path is None:
            return replace(op, status="failed", error="缺少源路径")
        required = capabilities.move if op.kind == OpKind.MOVE.value else capabilities.rename
        if not required:
            return replace(op, status="failed", error=f"端点不支持 {op.kind}")
        try:
            source_adapter, _, source_adapter_path = await self._preflight_context(
                op.payload.get("source") or op.payload.get("target"),
                op.source_path,
                source_capabilities,
                targets,
                targets_lock,
            )
            source_info = await source_adapter.stat(source_adapter_path)
        except (OSError, AppError) as exc:
            message = exc.message if isinstance(exc, AppError) else str(exc)
            return replace(op, status="failed", error=f"端点不可用: {message}")
        if source_info is None:
            return replace(op, status="failed", error="源文件不存在")
        if op.source_size is not None and source_info.size != op.source_size:
            return replace(op, status="failed", error="源文件大小已变化")
        if (
            op.source_mtime_ms is not None
            and source_info.mtime_ms is not None
            and source_info.mtime_ms != op.source_mtime_ms
        ):
            return replace(op, status="failed", error="源文件修改时间已变化")
        if op.source_path == op.target_path:
            return replace(op, status="skipped", error=None)
        try:
            target_info = await adapter.stat(adapter_path)
        except (OSError, AppError) as exc:
            return replace(op, status="failed", error=_unavailable_error(exc))
        if target_info is not None:
            return replace(op, status="failed", error="目标路径已存在")
        return op


__all__ = [
    "NamedPlan",
    "OperationDraft",
    "PlanDraft",
    "PlanInputs",
    "Planner",
]
