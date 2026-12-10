"""Item-level convenience actions: subtree traversal, ignore/restore, apply/undo."""

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, NotFoundError
from app.db.models import ChangeOp, ChangeSet, MediaItem
from app.domain.enums import (
    ChangeSetStatus,
    ItemKind,
    ItemStatus,
    OpKind,
    OpStatus,
)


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


def _include_required_mkdir(
    selected: Sequence[ChangeOp],
    changeset_ops: Sequence[ChangeOp],
    status: str,
) -> list[ChangeOp]:
    selected_ids = {operation.id for operation in selected}
    target_dirs = {
        parent
        for operation in selected
        if (parent := _target_parent(operation.target_path)) is not None
    }
    result = list(selected)
    for operation in changeset_ops:
        if operation.id in selected_ids:
            continue
        if operation.kind != OpKind.MKDIR.value or operation.status != status:
            continue
        target = operation.target_path
        if target is None:
            continue
        if any(
            directory == target or directory.startswith(target + "/")
            for directory in target_dirs
        ):
            result.append(operation)
    return result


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
    changeset_ops = list(
        await db.scalars(
            select(ChangeOp)
            .where(ChangeOp.changeset_id == changeset.id)
            .order_by(ChangeOp.created_at, ChangeOp.id)
        )
    )
    return changeset, _include_required_mkdir(selected, changeset_ops, status)


async def apply_item(
    db: AsyncSession, item_id: str
) -> tuple[ChangeSet, list[str]]:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    subtree = await collect_subtree(db, item_id)
    selected = await _select_subtree_ops(
        db,
        library_id=item.library_id,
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
    subtree = await collect_subtree(db, item_id)
    selected = await _select_subtree_ops(
        db,
        library_id=item.library_id,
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
