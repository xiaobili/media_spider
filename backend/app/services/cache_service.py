"""Delete local database scan/match records for a library or item subtree."""

from dataclasses import dataclass

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode, NotFoundError
from app.db.models import ChangeSet, Library, MediaFile, MediaItem, Override, Run
from app.domain.enums import ChangeSetStatus, ItemKind, MediaType, RunStatus
from app.pipeline.scraper import override_fingerprint
from app.services.item_service import collect_subtree


@dataclass(frozen=True, slots=True)
class CacheDeletionResult:
    deleted_items: int
    deleted_overrides: int


async def _ensure_library_idle(db: AsyncSession, library_id: str) -> None:
    active_run = await db.scalar(
        select(func.count())
        .select_from(Run)
        .where(
            Run.library_id == library_id,
            Run.status.in_([RunStatus.QUEUED.value, RunStatus.RUNNING.value]),
        )
    )
    if active_run:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库有运行中的识别任务"
        )
    applying = await db.scalar(
        select(func.count())
        .select_from(ChangeSet)
        .where(
            ChangeSet.library_id == library_id,
            ChangeSet.status == ChangeSetStatus.APPLYING.value,
        )
    )
    if applying:
        raise AppError(
            code=ErrorCode.LIBRARY_BUSY, message="同一媒体库正在应用变更单"
        )


def _override_titles(item: MediaItem) -> list[str]:
    titles: list[str] = []
    if item.parsed_title:
        titles.append(item.parsed_title)
    metadata = item.metadata_json or {}
    original = metadata.get("original_title")
    if isinstance(original, str) and original:
        titles.append(original)
    aliases = metadata.get("aliases")
    if isinstance(aliases, list):
        titles.extend(alias for alias in aliases if isinstance(alias, str))
    if not titles:
        titles.append(item.source_path.rstrip("/").rsplit("/", 1)[-1])
    return list(dict.fromkeys(titles))


async def clear_library_cache(
    db: AsyncSession, library_id: str
) -> CacheDeletionResult:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    await _ensure_library_idle(db, library_id)
    item_count = await db.scalar(
        select(func.count())
        .select_from(MediaItem)
        .where(MediaItem.library_id == library_id)
    )
    override_count = await db.scalar(
        select(func.count())
        .select_from(Override)
        .where(Override.library_id == library_id)
    )
    await db.execute(delete(Override).where(Override.library_id == library_id))
    await db.execute(delete(MediaItem).where(MediaItem.library_id == library_id))
    await db.commit()
    return CacheDeletionResult(
        deleted_items=int(item_count or 0),
        deleted_overrides=int(override_count or 0),
    )


async def clear_item_cache(db: AsyncSession, item_id: str) -> CacheDeletionResult:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    library = await db.get(Library, item.library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    await _ensure_library_idle(db, library.id)

    subtree = await collect_subtree(db, item_id)
    deleted_overrides = 0
    if item.kind in (ItemKind.MOVIE.value, ItemKind.TV.value):
        media_type = (
            MediaType.MOVIE
            if item.kind == ItemKind.MOVIE.value
            else MediaType(library.media_type)
        )
        size_bytes: int | None = None
        if media_type == MediaType.MOVIE:
            size_bytes = await db.scalar(
                select(func.max(MediaFile.size)).where(
                    MediaFile.item_id == item.id, MediaFile.role == "video"
                )
            )
        fingerprints = {
            override_fingerprint(
                library.id, media_type, title, item.year, size_bytes
            )
            for title in _override_titles(item)
        }
        deleted_overrides = int(
            await db.scalar(
                select(func.count())
                .select_from(Override)
                .where(
                    Override.library_id == library.id,
                    Override.fingerprint.in_(fingerprints),
                )
            )
            or 0
        )
        await db.execute(
            delete(Override).where(
                Override.library_id == library.id,
                Override.fingerprint.in_(fingerprints),
            )
        )

    await db.execute(
        delete(MediaItem).where(MediaItem.id.in_([entry.id for entry in subtree]))
    )
    await db.commit()
    return CacheDeletionResult(
        deleted_items=len(subtree),
        deleted_overrides=deleted_overrides,
    )
