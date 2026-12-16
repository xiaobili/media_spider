"""Item-level convenience actions: subtree traversal, ignore/restore, apply/undo, rename."""

from collections import defaultdict
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import close_adapter
from app.core.errors import AppError, ErrorCode, NotFoundError, ValidationError
from app.core.paths import (
    InvalidPathError,
    ensure_path_within_root,
    normalize_logical_path,
    path_inside,
)
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.domain.enums import (
    ChangeSetStatus,
    ItemKind,
    ItemStatus,
    OpKind,
    OpStatus,
)
from app.domain.target import TargetContext, normalize_target_context
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.preflight import PreflightService
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services.endpoint_service import build_adapter


async def collect_subtree(db: AsyncSession, item_id: str) -> list[MediaItem]:
    """Return the item followed by every descendant, breadth-first."""
    root = await db.get(MediaItem, item_id)
    if root is None:
        raise NotFoundError("条目不存在")

    result: list[MediaItem] = [root]
    seen: set[str] = {root.id}
    frontier = [root.id]
    while frontier:
        children = list(
            await db.scalars(
                select(MediaItem).where(MediaItem.parent_id.in_(frontier))
            )
        )
        frontier = []
        for child in children:
            if child.id in seen:
                continue
            seen.add(child.id)
            result.append(child)
            frontier.append(child.id)
    return result


async def top_item(db: AsyncSession, item: MediaItem) -> MediaItem:
    """Walk parent links to the top-level movie/tv item."""
    current = item
    seen: set[str] = set()
    while current.parent_id is not None and current.id not in seen:
        seen.add(current.id)
        parent = await db.get(MediaItem, current.parent_id)
        if parent is None:
            break
        current = parent
    return current


async def ignore_item(db: AsyncSession, item_id: str) -> MediaItem:
    items = await collect_subtree(db, item_id)
    for item in items:
        if item.status == ItemStatus.IGNORED.value:
            continue
        item.status_before_ignore = item.status
        item.status = ItemStatus.IGNORED.value
    await db.commit()
    return items[0]


async def restore_item(db: AsyncSession, item_id: str) -> MediaItem:
    items = await collect_subtree(db, item_id)
    for item in items:
        if item.status != ItemStatus.IGNORED.value:
            continue
        item.status = item.status_before_ignore or ItemStatus.PARSED.value
        item.status_before_ignore = None
    await db.commit()
    return items[0]


def is_top_kind(item: MediaItem) -> bool:
    return item.kind in (ItemKind.MOVIE.value, ItemKind.TV.value)


def _target_parent(path: str | None) -> str | None:
    if not path:
        return None
    parent, _, _ = path.rpartition("/")
    return parent or "/"


async def _select_subtree_ops(
    db: AsyncSession,
    *,
    library_id: str,
    item_ids: Sequence[str],
    status: str,
    changeset_statuses: Sequence[str],
) -> tuple[ChangeSet, list[ChangeOp]] | None:
    rows = list(
        await db.scalars(
            select(ChangeOp)
            .join(ChangeSet, ChangeOp.changeset_id == ChangeSet.id)
            .where(
                ChangeSet.library_id == library_id,
                ChangeSet.status.in_(list(changeset_statuses)),
                ChangeOp.item_id.in_(list(item_ids)),
                ChangeOp.status == status,
            )
            .order_by(ChangeSet.created_at.desc(), ChangeOp.created_at, ChangeOp.id)
        )
    )
    if not rows:
        return None
    changeset = await db.get(ChangeSet, rows[0].changeset_id)
    if changeset is None:
        return None
    selected = [row for row in rows if row.changeset_id == changeset.id]
    return changeset, selected


async def apply_item(
    db: AsyncSession, item_id: str
) -> tuple[ChangeSet, list[str]]:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    top = await top_item(db, item)
    subtree = await collect_subtree(db, top.id)
    selected = await _select_subtree_ops(
        db,
        library_id=top.library_id,
        item_ids=[entry.id for entry in subtree],
        status=OpStatus.PENDING.value,
        changeset_statuses=[
            ChangeSetStatus.PLANNED.value,
            ChangeSetStatus.PARTIALLY_APPLIED.value,
        ],
    )
    if selected is None:
        raise AppError(code=ErrorCode.NO_CHANGES, message="该条目没有待应用操作")
    changeset, operations = selected
    return changeset, [operation.id for operation in operations]


async def undo_item(
    db: AsyncSession, item_id: str
) -> tuple[ChangeSet, list[str]]:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    top = await top_item(db, item)
    subtree = await collect_subtree(db, top.id)
    selected = await _select_subtree_ops(
        db,
        library_id=top.library_id,
        item_ids=[entry.id for entry in subtree],
        status=OpStatus.APPLIED.value,
        changeset_statuses=[
            ChangeSetStatus.APPLIED.value,
            ChangeSetStatus.PARTIALLY_APPLIED.value,
        ],
    )
    if selected is None:
        raise AppError(code=ErrorCode.NO_CHANGES, message="该条目没有可撤销操作")
    changeset, operations = selected
    return changeset, [operation.id for operation in operations]


def _relative_target(library: Library, target_path: str) -> str:
    try:
        normalized = normalize_logical_path(target_path)
        ensure_path_within_root(normalized, library.root_path)
    except InvalidPathError as exc:
        raise ValidationError(str(exc)) from exc
    relative = path_inside(normalized, library.root_path)
    if not relative:
        raise AppError(code=ErrorCode.CONFLICT, message="目标路径不能是媒体库根目录")
    return "/" + relative


VIDEO_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".avi",
    ".ts",
    ".m2ts",
    ".mov",
    ".wmv",
    ".webm",
    ".flv",
    ".iso",
}


def _ensure_extension(target: str, source: str) -> str:
    target_name = target.rpartition("/")[2]
    lowered = target_name.lower()
    if any(lowered.endswith(extension) for extension in VIDEO_EXTENSIONS):
        return target
    source_name = source.rpartition("/")[2]
    if "." not in source_name:
        return target
    return f"{target}.{source_name.rpartition('.')[2]}"


def _context(endpoint: Endpoint, library: Library) -> dict[str, str]:
    return {"endpoint_id": endpoint.id, "root_path": library.root_path}


def _preload_directories(
    operations: Sequence[OperationDraft], default_context: TargetContext
) -> dict[TargetContext, set[str]]:
    directories: dict[TargetContext, set[str]] = {}
    for operation in operations:
        payload = operation.payload if isinstance(operation.payload, dict) else {}
        target_context = normalize_target_context(
            payload.get("target"), default_context
        )
        target_path = operation.target_path
        if isinstance(target_path, str) and target_path:
            directory = (
                target_path
                if operation.kind == OpKind.MKDIR.value
                else (_target_parent(target_path) or "/")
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
            source_context = normalize_target_context(
                raw_source, default_context
            )
            directories.setdefault(source_context, set()).add(
                _target_parent(operation.source_path) or "/"
            )
    return directories


async def rename_item(
    db: AsyncSession, item_id: str, target_path: str
) -> tuple[ChangeSet, list[str]]:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    if item.kind not in (ItemKind.MOVIE.value, ItemKind.EPISODE.value):
        raise AppError(
            code=ErrorCode.CONFLICT, message="只能直接重命名电影或单集视频"
        )
    library = await db.get(Library, item.library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    endpoint = await db.get(Endpoint, library.endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")
    videos = list(
        await db.scalars(
            select(MediaFile).where(
                MediaFile.item_id == item.id,
                MediaFile.role == "video",
            )
        )
    )
    if len(videos) != 1:
        raise AppError(
            code=ErrorCode.CONFLICT,
            message="重命名需要恰好一个视频文件，多版本请使用变更单",
        )
    video = videos[0]
    target = _ensure_extension(_relative_target(library, target_path), video.path)
    if target == video.path:
        raise AppError(code=ErrorCode.NO_CHANGES, message="目标路径与当前路径相同")

    source_parent = _target_parent(video.path) or "/"
    target_parent = _target_parent(target) or "/"
    context = _context(endpoint, library)
    drafts: list[OperationDraft] = []
    if target_parent != source_parent:
        drafts.append(
            OperationDraft(
                kind=OpKind.MKDIR.value,
                item_id=item.id,
                role=None,
                source_path=None,
                target_path=target_parent,
                payload={"target": context, "reason": "创建重命名目标目录"},
                confidence=None,
                reason="创建重命名目标目录",
            )
        )
    drafts.append(
        OperationDraft(
            kind=(
                OpKind.RENAME.value
                if target_parent == source_parent
                else OpKind.MOVE.value
            ),
            item_id=item.id,
            role="video",
            source_path=video.path,
            target_path=target,
            payload={
                "source": context,
                "target": context,
                "backup": "if_exists",
                "reason": "手动重命名",
                "source_file_id": video.id,
                "source_size": video.size,
                "source_mtime_ms": video.mtime_ms,
                "item_status": item.status,
                "gate": "auto",
            },
            confidence=100,
            reason="手动重命名",
        )
    )

    default_context = TargetContext(endpoint.id, library.root_path)
    adapter = build_adapter(endpoint)
    resolver = EndpointResolver(db, endpoint, adapter)
    try:
        snapshot = await DirectorySnapshot.preload(
            resolver, _preload_directories(drafts, default_context)
        )
        service = PreflightService(db, library, endpoint, resolver, snapshot)
        checked = await service.preflight(drafts)
    finally:
        await resolver.close()
        await close_adapter(adapter)

    video_op = checked[-1]
    if video_op.status == OpStatus.FAILED.value:
        raise ValidationError(video_op.error or "重命名预检失败")
    if video_op.status == OpStatus.SKIPPED.value:
        raise AppError(code=ErrorCode.NO_CHANGES, message="目标路径与当前路径相同")
    pending = [op for op in checked if op.status == OpStatus.PENDING.value]
    if not pending:
        raise AppError(code=ErrorCode.NO_CHANGES, message="没有需要执行的变更")

    changeset = ChangeSet(
        library_id=library.id,
        status=ChangeSetStatus.PLANNED.value,
        policy="review_all",
        stats_json={
            "selected": 1,
            "items": 1,
            "ops": len(pending),
            "skipped_noop": 0,
            "auto": 0,
            "review": len(pending),
        },
    )
    db.add(changeset)
    await db.flush()
    created: list[ChangeOp] = []
    for operation in pending:
        payload = dict(operation.payload)
        payload["reason"] = operation.reason
        payload.setdefault("enabled", True)
        row = ChangeOp(
            changeset_id=changeset.id,
            item_id=operation.item_id,
            kind=operation.kind,
            role=operation.role,
            source_path=operation.source_path,
            target_path=operation.target_path,
            payload_json=payload,
            confidence=operation.confidence,
            status=operation.status,
            error=operation.error,
        )
        db.add(row)
        created.append(row)
    await db.commit()
    return changeset, [row.id for row in created]


async def collect_related_items(
    db: AsyncSession, item_ids: Sequence[str]
) -> list[MediaItem]:
    """Return the referenced items plus all ancestors, deduplicated."""
    wanted = {item_id for item_id in item_ids if item_id}
    if not wanted:
        return []
    direct = list(
        await db.scalars(select(MediaItem).where(MediaItem.id.in_(list(wanted))))
    )
    related: list[MediaItem] = []
    seen: set[str] = set()
    for item in direct:
        current: MediaItem | None = item
        while current is not None and current.id not in seen:
            seen.add(current.id)
            related.append(current)
            if current.parent_id is None:
                break
            current = await db.get(MediaItem, current.parent_id)
    return related


async def item_history(
    db: AsyncSession,
    item_id: str,
    *,
    page: int,
    page_size: int,
) -> tuple[MediaItem, list[MediaItem], list[tuple[ChangeSet, list[ChangeOp]]], int]:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    subtree_ids = [entry.id for entry in await collect_subtree(db, item_id)]

    join = ChangeOp.changeset_id == ChangeSet.id
    condition = ChangeOp.item_id.in_(subtree_ids)
    total = await db.scalar(
        select(func.count(func.distinct(ChangeSet.id)))
        .select_from(ChangeSet)
        .join(ChangeOp, join)
        .where(condition)
    )
    changesets = list(
        await db.scalars(
            select(ChangeSet)
            .join(ChangeOp, join)
            .where(condition)
            .distinct()
            .order_by(ChangeSet.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    )
    if not changesets:
        return item, [], [], int(total or 0)

    changeset_ids = [changeset.id for changeset in changesets]
    operations = list(
        await db.scalars(
            select(ChangeOp)
            .where(
                ChangeOp.changeset_id.in_(changeset_ids),
                ChangeOp.item_id.in_(subtree_ids),
            )
            .order_by(ChangeOp.created_at, ChangeOp.id)
        )
    )
    grouped: dict[str, list[ChangeOp]] = defaultdict(list)
    for operation in operations:
        grouped[operation.changeset_id].append(operation)
    entries = [
        (changeset, grouped.get(changeset.id, [])) for changeset in changesets
    ]
    related = await collect_related_items(
        db, [operation.item_id for operation in operations if operation.item_id]
    )
    return item, related, entries, int(total or 0)
