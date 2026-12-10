"""Item-level convenience actions: subtree traversal, ignore/restore."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.db.models import MediaItem
from app.domain.enums import ItemKind, ItemStatus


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
