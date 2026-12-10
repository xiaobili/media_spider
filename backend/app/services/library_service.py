"""Library statistics and endpoint path testing."""

import time
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import close_adapter
from app.core.errors import AppError
from app.core.paths import join_logical_path
from app.db.models import Endpoint, Library, MediaItem, Run
from app.domain.enums import ItemStatus
from app.services.endpoint_service import build_adapter


@dataclass(frozen=True, slots=True)
class LibraryStats:
    item_count: int
    review_count: int
    missing_count: int
    last_run_at: str | None
    last_run_status: str | None


async def library_stats(db: AsyncSession, library_id: str) -> LibraryStats:
    item_count = await db.scalar(
        select(func.count())
        .select_from(MediaItem)
        .where(
            MediaItem.library_id == library_id,
            MediaItem.status != ItemStatus.MISSING.value,
        )
    )
    review_count = await db.scalar(
        select(func.count())
        .select_from(MediaItem)
        .where(
            MediaItem.library_id == library_id,
            MediaItem.status == ItemStatus.NEEDS_REVIEW.value,
        )
    )
    missing_count = await db.scalar(
        select(func.count())
        .select_from(MediaItem)
        .where(
            MediaItem.library_id == library_id,
            MediaItem.status == ItemStatus.MISSING.value,
        )
    )
    last_run = await db.scalar(
        select(Run)
        .where(Run.library_id == library_id)
        .order_by(Run.created_at.desc())
        .limit(1)
    )

    return LibraryStats(
        item_count=int(item_count or 0),
        review_count=int(review_count or 0),
        missing_count=int(missing_count or 0),
        last_run_at=last_run.created_at if last_run else None,
        last_run_status=last_run.status if last_run else None,
    )


def library_endpoint_path(library: Library, endpoint: Endpoint) -> str:
    return join_logical_path(endpoint.root_path, library.root_path)


async def test_library(
    library: Library, endpoint: Endpoint
) -> tuple[bool, int | None, str | None]:
    path = library_endpoint_path(library, endpoint)
    started = time.perf_counter()
    adapter = None
    try:
        adapter = build_adapter(endpoint)
        info = await adapter.stat(path)
    except AppError as exc:
        return False, None, exc.message
    except OSError as exc:
        return False, None, str(exc)
    finally:
        if adapter is not None:
            await close_adapter(adapter)

    latency_ms = int((time.perf_counter() - started) * 1000)
    if info is None or not info.is_dir:
        return False, latency_ms, "路径不存在或不是目录"
    return True, latency_ms, None
