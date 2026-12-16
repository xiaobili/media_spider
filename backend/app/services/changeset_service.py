"""Change set creation, persistence and operation editing."""

import asyncio
from collections.abc import Sequence
from dataclasses import replace
from typing import Any
from weakref import WeakKeyDictionary

from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.adapters.base import close_adapter
from app.core.errors import (
    AppError,
    ErrorCode,
    NotFoundError,
    PreflightError,
    ValidationError,
)
from app.core.paths import InvalidPathError, normalize_logical_path
from app.db.models import (
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    Run,
)
from app.domain.changeset import parse_payload
from app.domain.digests import canonical_text_digest
from app.domain.enums import ChangeSetStatus, OpKind, OpStatus
from app.domain.target import TargetContext, normalize_target_context
from app.pipeline.execution.scheduler import (
    DependencyError,
    OperationGraph,
    build_operation_graph,
    dependency_node,
)
from app.pipeline.planner import OperationDraft, Planner
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.preflight import PreflightService
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services import gating_service, naming_service
from app.services.endpoint_service import build_adapter


def _operation_payload(operation: ChangeOp | OperationDraft) -> dict[str, Any]:
    if isinstance(operation, OperationDraft):
        return operation.payload
    payload = operation.payload_json
    return payload if isinstance(payload, dict) else {}


def _stats(
    operations: Sequence[ChangeOp | OperationDraft],
    *,
    items: int,
    skipped_noop: int,
) -> dict[str, int]:
    pending = sum(1 for op in operations if op.status == OpStatus.PENDING.value)
    auto = review = 0
    for operation in operations:
        gate = _operation_payload(operation).get("gate")
        if gate == gating_service.GATE_AUTO:
            auto += 1
        elif gate in (gating_service.GATE_REVIEW, gating_service.GATE_SUSPECT):
            review += 1
    return {
        "selected": pending,
        "items": items,
        "ops": len(operations),
        "skipped_noop": skipped_noop,
        "auto": auto,
        "review": review,
    }


def auto_operation_ids(operations: Sequence[ChangeOp]) -> list[str]:
    """Pending operation ids selected for automatic application."""
    return [
        operation.id
        for operation in operations
        if operation.status == OpStatus.PENDING.value
        and _operation_payload(operation).get("gate") == gating_service.GATE_AUTO
    ]


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _validate_payload(kind: str, payload: dict[str, Any]) -> None:
    try:
        parse_payload(kind, payload)
    except PydanticValidationError as exc:
        raise ValidationError(f"操作负载不合法: {exc}") from exc


def _preload_directories(
    operation: OperationDraft, default_context: TargetContext
) -> dict[TargetContext, set[str]]:
    payload = operation.payload if isinstance(operation.payload, dict) else {}
    directories: dict[TargetContext, set[str]] = {}
    target_context = normalize_target_context(
        payload.get("target"), default_context
    )
    target_path = operation.target_path
    if isinstance(target_path, str) and target_path:
        try:
            normalized = normalize_logical_path(target_path)
        except InvalidPathError:
            pass
        else:
            directory = (
                normalized
                if operation.kind == OpKind.MKDIR.value
                else _dirname(normalized)
            )
            directories.setdefault(target_context, set()).add(directory)
    if (
        operation.kind in (OpKind.RENAME.value, OpKind.MOVE.value)
        and isinstance(operation.source_path, str)
        and operation.source_path
    ):
        raw_source = payload.get("source")
        if raw_source is None:
            raw_source = payload.get("target")
        source_context = normalize_target_context(raw_source, default_context)
        try:
            normalized_source = normalize_logical_path(operation.source_path)
        except InvalidPathError:
            pass
        else:
            directories.setdefault(source_context, set()).add(
                _dirname(normalized_source)
            )
    return directories


async def _find_conflicting_operation(
    db: AsyncSession,
    *,
    changeset_id: str,
    operation_id: str,
    candidate: OperationDraft,
    default_context: TargetContext,
) -> str | None:
    candidate_node = dependency_node(candidate, 0, default_context)
    candidate_key = candidate_node.target
    if candidate_key is None:
        return None
    others = await get_operations(db, changeset_id)
    for index, other in enumerate(others):
        if other.id == operation_id:
            continue
        node = dependency_node(other, index + 1, default_context)
        for key in (node.target, node.source):
            if key is not None and key == candidate_key:
                return other.id
    return None


async def delete_changeset(database: Any, changeset_id: str) -> None:
    """Delete a changeset and its operations (automation rollback)."""
    async with database.session_factory() as db:
        await db.execute(delete(ChangeOp).where(ChangeOp.changeset_id == changeset_id))
        await db.execute(delete(ChangeSet).where(ChangeSet.id == changeset_id))
        await db.commit()


async def retry_changeset(
    db: AsyncSession, *, changeset_id: str
) -> tuple[ChangeSet, list[str]]:
    """Reset enabled failed ops and claim the changeset atomically."""
    changeset = await get_changeset(db, changeset_id)
    if changeset.status not in (
        ChangeSetStatus.FAILED.value,
        ChangeSetStatus.PARTIALLY_APPLIED.value,
    ):
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="当前变更单状态不允许重试",
        )
    operations, graph = await _changeset_graph(db, changeset)
    retryable = [
        operation
        for operation in operations
        if operation.status == OpStatus.FAILED.value
        and _operation_enabled(operation)
    ]
    if not retryable:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="没有可重试的失败操作",
        )
    retry_ids = [operation.id for operation in retryable]
    # Validate the dependency closure as if the failed ops were pending again
    # before mutating any persisted state.
    effective = _apply_closure_ids(
        operations,
        graph,
        retry_ids,
        pending_ids=frozenset(retry_ids),
    )
    await _ensure_library_free(db, changeset.library_id, changeset.id)
    for operation in retryable:
        operation.status = OpStatus.PENDING.value
        operation.error = None

    changeset.status = ChangeSetStatus.PLANNED.value
    changeset.applied_at = None
    changeset.undone_at = None
    stats = changeset.stats_json or {}
    changeset.stats_json = _stats(
        operations,
        items=int(stats.get("items", 0)),
        skipped_noop=int(stats.get("skipped_noop", 0)),
    )
    changeset.status = ChangeSetStatus.APPLYING.value
    await db.commit()
    return changeset, effective


_apply_locks: WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Lock]
] = WeakKeyDictionary()


def _library_lock(library_id: str) -> asyncio.Lock:
    """Serialize apply/undo claims per library within this process."""
    loop = asyncio.get_running_loop()
    locks = _apply_locks.setdefault(loop, {})
    return locks.setdefault(library_id, asyncio.Lock())


async def create_changeset(
    db: AsyncSession,
    *,
    library_id: str,
    item_ids: Sequence[str] | None = None,
    public_base_url: str | None = None,
) -> ChangeSet:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    endpoint = await db.get(Endpoint, library.endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")

    template = await naming_service.resolve_template(db, library)
    adapter = build_adapter(endpoint)
    try:
        planner = Planner(
            db, library, endpoint, adapter, template, public_base_url=public_base_url
        )
        draft, snapshot, resolver = await planner.async_plan(item_ids)
        try:
            preflight = PreflightService(
                db, library, endpoint, resolver, snapshot
            )
            operations = await preflight.preflight(draft.operations)
        finally:
            await resolver.close()
    finally:
        await close_adapter(adapter)

    pending_file_targets = {
        op.target_path
        for op in operations
        if op.status == OpStatus.PENDING.value and op.kind != OpKind.MKDIR.value
    }
    operations = [
        op
        for op in operations
        if not (
            op.kind == OpKind.MKDIR.value
            and op.status == OpStatus.PENDING.value
            and not any(
                target is not None
                and (target.rpartition("/")[0] or "/") == op.target_path
                for target in pending_file_targets
            )
        )
    ]

    gates = gating_service.assign_gates(
        operations,
        apply_policy=library.apply_policy,
        auto_threshold=library.auto_threshold,
        review_threshold=library.review_threshold,
    )
    for operation, gate in zip(operations, gates, strict=True):
        if gate is not None:
            operation.payload["gate"] = gate

    pending = [op for op in operations if op.status == OpStatus.PENDING.value]
    failed = [op for op in operations if op.status == OpStatus.FAILED.value]
    skipped = [op for op in operations if op.status == OpStatus.SKIPPED.value]
    if not pending:
        if failed:
            raise PreflightError(
                "所有操作均未通过预检",
                detail={"failed": len(failed), "reasons": [op.error for op in failed[:5]]},
            )
        raise AppError(code=ErrorCode.NO_CHANGES, message="没有需要执行的变更")

    stats = _stats(
        operations,
        items=len(draft.top_item_ids),
        skipped_noop=draft.skipped_noop + len(skipped),
    )
    changeset = ChangeSet(
        library_id=library.id,
        status=ChangeSetStatus.PLANNED.value,
        policy=library.apply_policy,
        stats_json=stats,
    )
    db.add(changeset)
    await db.flush()

    for operation in operations:
        payload = dict(operation.payload)
        payload["reason"] = operation.reason
        payload.setdefault("enabled", True)
        content_sha256 = operation.content_sha256
        if content_sha256 is None:
            raw_sha = payload.get("content_sha256")
            if isinstance(raw_sha, str) and raw_sha:
                content_sha256 = raw_sha
        if operation.kind == OpKind.WRITE_TEXT.value:
            if content_sha256 is None:
                content = payload.get("content")
                if isinstance(content, str):
                    content_sha256 = canonical_text_digest(content)
            if content_sha256 is not None:
                payload["content_sha256"] = content_sha256
        _validate_payload(operation.kind, payload)
        db.add(
            ChangeOp(
                changeset_id=changeset.id,
                item_id=operation.item_id,
                kind=operation.kind,
                role=operation.role,
                source_path=operation.source_path,
                target_path=operation.target_path,
                payload_json=payload,
                confidence=operation.confidence,
                status=operation.status,
                content_sha256=content_sha256,
                error=operation.error,
            )
        )
    await db.commit()
    return changeset


async def get_changeset(db: AsyncSession, changeset_id: str) -> ChangeSet:
    changeset = await db.get(ChangeSet, changeset_id)
    if changeset is None:
        raise NotFoundError("变更单不存在")
    return changeset


async def get_operations(db: AsyncSession, changeset_id: str) -> list[ChangeOp]:
    return list(
        await db.scalars(
            select(ChangeOp)
            .where(ChangeOp.changeset_id == changeset_id)
            .order_by(ChangeOp.created_at, ChangeOp.id)
        )
    )


async def _operation_draft(
    db: AsyncSession, operation: ChangeOp
) -> OperationDraft:
    payload = operation.payload_json or {}
    source_size: int | None = None
    source_mtime_ms: int | None = None
    if operation.source_path is not None and operation.item_id is not None:
        media_file = await db.scalar(
            select(MediaFile).where(
                MediaFile.item_id == operation.item_id,
                MediaFile.path == operation.source_path,
            )
        )
        if media_file is not None:
            source_size = media_file.size
            source_mtime_ms = media_file.mtime_ms
    if source_size is None:
        raw_size = payload.get("source_size")
        if isinstance(raw_size, int) and not isinstance(raw_size, bool):
            source_size = raw_size
    if source_mtime_ms is None:
        raw_mtime = payload.get("source_mtime_ms")
        if isinstance(raw_mtime, int) and not isinstance(raw_mtime, bool):
            source_mtime_ms = raw_mtime
    content_sha256 = operation.content_sha256
    if content_sha256 is None:
        raw_sha = payload.get("content_sha256")
        if isinstance(raw_sha, str) and raw_sha:
            content_sha256 = raw_sha
    return OperationDraft(
        kind=operation.kind,
        item_id=operation.item_id,
        role=operation.role,
        source_path=operation.source_path,
        target_path=operation.target_path,
        payload=payload,
        confidence=operation.confidence,
        reason=payload.get("reason"),
        status=operation.status,
        error=operation.error,
        source_size=source_size,
        source_mtime_ms=source_mtime_ms,
        content_sha256=content_sha256,
    )


async def update_operation(
    db: AsyncSession,
    *,
    changeset_id: str,
    operation_id: str,
    target_path: str | None = None,
    target_provided: bool = False,
    enabled: bool | None = None,
) -> ChangeOp:
    changeset = await get_changeset(db, changeset_id)
    if changeset.status not in (
        ChangeSetStatus.PLANNED.value,
        ChangeSetStatus.PARTIALLY_APPLIED.value,
    ):
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="当前变更单状态不允许编辑操作",
        )
    operation = await db.get(ChangeOp, operation_id)
    if operation is None or operation.changeset_id != changeset_id:
        raise NotFoundError("变更操作不存在")
    if operation.status not in (
        OpStatus.PENDING.value,
        OpStatus.SKIPPED.value,
        OpStatus.FAILED.value,
    ):
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="只能编辑待应用、已跳过或失败的操作",
        )

    library = await db.get(Library, changeset.library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    endpoint = await db.get(Endpoint, library.endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")
    default_context = TargetContext(endpoint.id, library.root_path)

    new_target_path = operation.target_path
    new_kind = operation.kind
    if target_provided:
        if target_path is None:
            raise ValidationError("target_path 不能为空")
        try:
            new_target_path = normalize_logical_path(target_path)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
        if operation.kind in (OpKind.RENAME.value, OpKind.MOVE.value):
            source_dir = (operation.source_path or "").rpartition("/")[0] or "/"
            target_dir = new_target_path.rpartition("/")[0] or "/"
            new_kind = (
                OpKind.RENAME.value
                if source_dir == target_dir
                else OpKind.MOVE.value
            )

    payload = dict(operation.payload_json or {})
    current_enabled = bool(payload.get("enabled", operation.status != OpStatus.SKIPPED.value))
    if enabled is not None:
        current_enabled = enabled
    payload["enabled"] = current_enabled
    if new_kind == OpKind.WRITE_TEXT.value:
        content = payload.get("content")
        if isinstance(content, str) and not payload.get("content_sha256"):
            payload["content_sha256"] = canonical_text_digest(content)
    _validate_payload(new_kind, payload)

    if target_provided:
        probe = OperationDraft(
            kind=new_kind,
            item_id=operation.item_id,
            role=operation.role,
            source_path=operation.source_path,
            target_path=new_target_path,
            payload=payload,
            confidence=operation.confidence,
            reason=payload.get("reason"),
        )
        conflicting_id = await _find_conflicting_operation(
            db,
            changeset_id=changeset_id,
            operation_id=operation.id,
            candidate=probe,
            default_context=default_context,
        )
        if conflicting_id is not None:
            raise AppError(
                code=ErrorCode.PATH_CONFLICT,
                message=f"目标路径与操作 {conflicting_id} 冲突: {new_target_path}",
                detail={
                    "conflicting_op_id": conflicting_id,
                    "target_path": new_target_path,
                },
            )

    if not current_enabled:
        status = OpStatus.SKIPPED.value
        error = None
        payload.pop("gate", None)
    else:
        # Preflight performs provider I/O. Build the candidate draft and run it
        # before mutating ``operation``: a flush here would hold SQLite's single
        # writer lock across every network round trip, making unrelated writers
        # (an apply, the session touch) fail with "database is locked".
        draft = await _operation_draft(db, operation)
        candidate = replace(
            draft,
            kind=new_kind,
            target_path=new_target_path,
            payload=payload,
            status=OpStatus.PENDING.value,
            error=None,
        )
        directories = _preload_directories(candidate, default_context)
        adapter = build_adapter(endpoint)
        resolver = EndpointResolver(db, endpoint, adapter)
        try:
            snapshot = await DirectorySnapshot.preload(resolver, directories)
            service = PreflightService(
                db, library, endpoint, resolver, snapshot
            )
            checked = await service.preflight([candidate])
            result = checked[0]
        finally:
            await resolver.close()
            await close_adapter(adapter)
        status = result.status
        error = result.error
        if result.content_sha256 is not None:
            operation.content_sha256 = result.content_sha256
            if new_kind == OpKind.WRITE_TEXT.value:
                payload["content_sha256"] = result.content_sha256
        if status == OpStatus.PENDING.value and not payload.get("gate"):
            [payload["gate"]] = gating_service.assign_gates(
                [result],
                apply_policy=library.apply_policy,
                auto_threshold=library.auto_threshold,
                review_threshold=library.review_threshold,
            )

    operation.target_path = new_target_path
    operation.kind = new_kind
    operation.status = status
    operation.error = error
    operation.payload_json = payload
    flag_modified(operation, "payload_json")

    operations = await get_operations(db, changeset_id)
    items = int((changeset.stats_json or {}).get("items", 0))
    skipped_noop = int((changeset.stats_json or {}).get("skipped_noop", 0))
    changeset.stats_json = _stats(operations, items=items, skipped_noop=skipped_noop)
    await db.commit()
    return operation


async def recover_interrupted_changesets(db: AsyncSession) -> int:
    changesets = list(
        await db.scalars(
            select(ChangeSet).where(ChangeSet.status == ChangeSetStatus.APPLYING.value)
        )
    )
    for changeset in changesets:
        changeset.status = ChangeSetStatus.PARTIALLY_APPLIED.value
    operations = list(
        await db.scalars(
            select(ChangeOp).where(ChangeOp.status == OpStatus.RUNNING.value)
        )
    )
    for operation in operations:
        payload = dict(operation.payload_json or {})
        action = payload.pop("action", None)
        operation.payload_json = payload
        if action == "undo":
            operation.status = OpStatus.APPLIED.value
            operation.error = "撤销被中断，可重试"
        else:
            operation.status = OpStatus.PENDING.value
            operation.error = None
    if changesets or operations:
        await db.commit()
    return len(changesets)


async def _ensure_library_free(
    db: AsyncSession, library_id: str, changeset_id: str
) -> None:
    active_run = await db.scalar(
        select(func.count())
        .select_from(Run)
        .where(
            Run.library_id == library_id,
            Run.status.in_(["queued", "running"]),
        )
    )
    if active_run:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库有运行中的识别任务"
        )
    applying = await db.scalar(
        select(ChangeSet).where(
            ChangeSet.library_id == library_id,
            ChangeSet.status == ChangeSetStatus.APPLYING.value,
            ChangeSet.id != changeset_id,
        )
    )
    if applying is not None:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库正在应用另一个变更单"
        )


async def _changeset_graph(
    db: AsyncSession, changeset: ChangeSet
) -> tuple[list[ChangeOp], OperationGraph]:
    library = await db.get(Library, changeset.library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    endpoint = await db.get(Endpoint, library.endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")
    default_context = TargetContext(endpoint.id, library.root_path)
    operations = await get_operations(db, changeset.id)
    nodes = [
        dependency_node(operation, index, default_context)
        for index, operation in enumerate(operations)
    ]
    try:
        graph = build_operation_graph(nodes)
    except DependencyError as exc:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message=str(exc) or "操作依赖无法满足",
        ) from exc
    return operations, graph


def _operation_enabled(operation: ChangeOp) -> bool:
    payload = operation.payload_json or {}
    return payload.get("enabled", True) is not False


def _selected_operation_ids(
    operations: Sequence[ChangeOp],
    op_ids: Sequence[str] | None,
    *,
    required_status: str,
    action_label: str,
) -> list[str]:
    if op_ids:
        selected = list(dict.fromkeys(op_ids))
        known = {operation.id: operation for operation in operations}
        unknown = [op_id for op_id in selected if op_id not in known]
        if unknown:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message=f"操作不存在: {', '.join(unknown)}",
            )
        invalid = [
            op_id
            for op_id in selected
            if known[op_id].status != required_status
        ]
        if invalid:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message=f"操作当前状态不允许{action_label}: {', '.join(invalid)}",
            )
        return selected
    return [
        operation.id
        for operation in operations
        if operation.status == required_status
    ]


def _apply_closure_ids(
    operations: Sequence[ChangeOp],
    graph: OperationGraph,
    selected: Sequence[str],
    *,
    pending_ids: frozenset[str] = frozenset(),
) -> list[str]:
    try:
        closure = graph.expand_selection(selected, action="apply")
    except DependencyError as exc:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message=str(exc) or "操作依赖无法满足",
        ) from exc
    by_id = {operation.id: operation for operation in operations}
    effective: list[str] = []
    for op_id in closure:
        operation = by_id[op_id]
        status = (
            OpStatus.PENDING.value
            if op_id in pending_ids
            else operation.status
        )
        if status == OpStatus.PENDING.value:
            effective.append(op_id)
        elif status == OpStatus.APPLIED.value or (
            status == OpStatus.SKIPPED.value and _operation_enabled(operation)
        ):
            continue
        else:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message=f"依赖操作未就绪: {op_id} ({status})",
                detail={"missing_dependency": op_id},
            )
    if not effective:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="没有可应用的操作",
        )
    return effective


def _undo_closure_ids(
    operations: Sequence[ChangeOp],
    graph: OperationGraph,
    selected: Sequence[str],
) -> list[str]:
    try:
        closure = graph.expand_selection(selected, action="undo")
    except DependencyError as exc:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message=str(exc) or "操作依赖无法满足",
        ) from exc
    by_id = {operation.id: operation for operation in operations}
    effective: list[str] = []
    satisfied = {
        OpStatus.SKIPPED.value,
        OpStatus.UNDONE.value,
        OpStatus.FAILED.value,
    }
    for op_id in closure:
        operation = by_id[op_id]
        status = operation.status
        if status == OpStatus.APPLIED.value:
            effective.append(op_id)
        elif status in satisfied:
            continue
        else:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message=f"依赖操作未就绪: {op_id} ({status})",
                detail={"missing_dependency": op_id},
            )
    if not effective:
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="没有可撤销的操作",
        )
    return effective


async def begin_apply(
    db: AsyncSession,
    *,
    changeset_id: str,
    op_ids: Sequence[str] | None = None,
) -> tuple[ChangeSet, list[str]]:
    changeset = await get_changeset(db, changeset_id)
    if changeset.status not in (
        ChangeSetStatus.PLANNED.value,
        ChangeSetStatus.PARTIALLY_APPLIED.value,
    ):
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="当前变更单状态不允许应用",
        )
    async with _library_lock(changeset.library_id):
        await _ensure_library_free(db, changeset.library_id, changeset.id)
        operations, graph = await _changeset_graph(db, changeset)
        selected = _selected_operation_ids(
            operations,
            op_ids,
            required_status=OpStatus.PENDING.value,
            action_label="应用",
        )
        if not selected:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message="没有可应用的操作",
            )
        effective = _apply_closure_ids(operations, graph, selected)
        changeset.status = ChangeSetStatus.APPLYING.value
        await db.commit()
    return changeset, effective


async def begin_undo(
    db: AsyncSession,
    *,
    changeset_id: str,
    op_ids: Sequence[str] | None = None,
) -> tuple[ChangeSet, list[str]]:
    changeset = await get_changeset(db, changeset_id)
    if changeset.status not in (
        ChangeSetStatus.APPLIED.value,
        ChangeSetStatus.PARTIALLY_APPLIED.value,
    ):
        raise AppError(
            code=ErrorCode.CHANGESET_STATE_INVALID,
            message="当前变更单状态不允许撤销",
        )
    async with _library_lock(changeset.library_id):
        await _ensure_library_free(db, changeset.library_id, changeset.id)
        operations, graph = await _changeset_graph(db, changeset)
        selected = _selected_operation_ids(
            operations,
            op_ids,
            required_status=OpStatus.APPLIED.value,
            action_label="撤销",
        )
        if not selected:
            raise AppError(
                code=ErrorCode.CHANGESET_STATE_INVALID,
                message="没有可撤销的操作",
            )
        effective = _undo_closure_ids(operations, graph, selected)
        changeset.status = ChangeSetStatus.APPLYING.value
        await db.commit()
    return changeset, effective
