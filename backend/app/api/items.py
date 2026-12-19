"""Item listing, detail, single-item scan and manual match."""

from typing import Any, Literal, cast

from fastapi import APIRouter, Depends, Query, Request
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_db_session,
    get_settings,
    require_csrf,
    require_user,
)
from app.api.mappers import change_op_to_dto, changeset_summary_to_dto, run_accepted
from app.api.schemas import (
    CacheDeleteDTO,
    CandidateDTO,
    ChangeSetAckDTO,
    FileRoleLiteral,
    ItemDetailDTO,
    ItemFileDTO,
    ItemHistoryDTO,
    ItemHistoryEntryDTO,
    ItemKindLiteral,
    ItemMatchDTO,
    ItemMetadataDTO,
    ItemRenameDTO,
    ItemStatusLiteral,
    ItemSummaryDTO,
    PageDTO,
    ProviderNameLiteral,
    ProviderSearchResultDTO,
    RunAcceptedDTO,
)
from app.core.config import Settings
from app.core.crypto import SecretCipher
from app.core.errors import (
    AppError,
    ErrorCode,
    NotFoundError,
    ProviderError,
    ValidationError,
)
from app.core.paths import join_logical_path
from app.db.models import Candidate, Library, MediaFile, MediaItem
from app.domain.enums import ItemKind, ItemStatus, MediaType, RunKind
from app.pipeline.scraper import Scraper
from app.providers.base import CandidateData, ScrapeQuery
from app.providers.registry import build_providers, close_providers
from app.services import cache_service, changeset_service, item_service, run_service

router = APIRouter(prefix="/api/items", tags=["items"])


def _display_path(library: Library, item: MediaItem) -> str:
    return join_logical_path(library.root_path, item.source_path)


def _summary(
    item: MediaItem,
    library: Library,
    counts: dict[str, tuple[int | None, int | None]] | None = None,
) -> ItemSummaryDTO:
    metadata = _metadata_fields(item)
    season_count: int | None = None
    episode_count: int | None = None
    if item.kind == ItemKind.TV.value:
        season_count, episode_count = (counts or {}).get(item.id, (0, 0))
    return ItemSummaryDTO(
        id=item.id,
        library_id=item.library_id,
        parent_id=item.parent_id,
        kind=cast(ItemKindLiteral, item.kind),
        source_path=item.source_path,
        display_path=_display_path(library, item),
        title=item.parsed_title,
        year=item.year,
        season=item.season,
        episode_start=item.episode_start,
        episode_end=item.episode_end,
        status=cast(ItemStatusLiteral, item.status),
        confidence=item.confidence,
        provider=cast(ProviderNameLiteral, item.match_provider)
        if item.match_provider
        else None,
        provider_id=item.match_id,
        poster_url=metadata["poster_url"],
        matched_title=metadata["matched_title"],
        original_title=metadata["original_title"],
        genres=metadata["genres"],
        rating=metadata["rating"],
        runtime_minutes=metadata["runtime_minutes"],
        season_count=season_count,
        episode_count=episode_count,
        updated_at=item.updated_at,
    )


def _metadata_fields(item: MediaItem) -> dict[str, Any]:
    payload = item.metadata_json or {}
    poster_url = payload.get("poster_url")
    original_title = payload.get("original_title")
    matched_title = payload.get("title")
    genres = payload.get("genres")
    rating = payload.get("rating")
    runtime_minutes = payload.get("runtime_minutes")
    return {
        "poster_url": poster_url if isinstance(poster_url, str) else None,
        "matched_title": matched_title
        if isinstance(matched_title, str)
        else item.parsed_title,
        "original_title": original_title if isinstance(original_title, str) else None,
        "genres": [genre for genre in genres if isinstance(genre, str)]
        if isinstance(genres, list)
        else [],
        "rating": float(rating) if isinstance(rating, (int, float)) else None,
        "runtime_minutes": runtime_minutes
        if isinstance(runtime_minutes, int)
        else None,
    }


async def _counts_for_tops(
    db: AsyncSession, tops: list[MediaItem]
) -> dict[str, tuple[int | None, int | None]]:
    """Batch season/episode counts for the tv items on one page."""
    tv_ids = [item.id for item in tops if item.kind == ItemKind.TV.value]
    if not tv_ids:
        return {}
    children = (
        await db.scalars(
            select(MediaItem).where(
                MediaItem.parent_id.in_(tv_ids),
                MediaItem.status != ItemStatus.MISSING.value,
            )
        )
    ).all()
    seasons_by_parent: dict[str, list[MediaItem]] = {}
    episodes_by_parent: dict[str, list[MediaItem]] = {}
    for child in children:
        if child.parent_id is None:
            continue
        if child.kind == ItemKind.SEASON.value:
            seasons_by_parent.setdefault(child.parent_id, []).append(child)
        elif child.kind == ItemKind.EPISODE.value:
            episodes_by_parent.setdefault(child.parent_id, []).append(child)

    season_ids = [season.id for season in children if season.kind == ItemKind.SEASON.value]
    if season_ids:
        grandchildren = (
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.parent_id.in_(season_ids),
                    MediaItem.kind == ItemKind.EPISODE.value,
                    MediaItem.status != ItemStatus.MISSING.value,
                )
            )
        ).all()
        for episode in grandchildren:
            if episode.parent_id is not None:
                episodes_by_parent.setdefault(episode.parent_id, []).append(episode)

    counts: dict[str, tuple[int | None, int | None]] = {}
    for item_id in tv_ids:
        seasons = seasons_by_parent.get(item_id, [])
        if seasons:
            episode_count = sum(
                len(episodes_by_parent.get(season.id, [])) for season in seasons
            )
            counts[item_id] = (len(seasons), episode_count)
            continue
        episodes = episodes_by_parent.get(item_id, [])
        season_numbers = {
            episode.season for episode in episodes if episode.season is not None
        }
        counts[item_id] = (
            len(season_numbers) if season_numbers else 1,
            len(episodes),
        )
    return counts


def _metadata(item: MediaItem) -> ItemMetadataDTO | None:
    payload = item.metadata_json or {}
    if not payload.get("title"):
        return None
    try:
        return ItemMetadataDTO.model_validate(payload)
    except PydanticValidationError:
        return None


def _file_dto(media_file: MediaFile) -> ItemFileDTO:
    return ItemFileDTO(
        id=media_file.id,
        path=media_file.path,
        role=cast(FileRoleLiteral, media_file.role),
        size=media_file.size,
        mtime_ms=media_file.mtime_ms,
        hash=media_file.hash,
        last_seen_at=media_file.last_seen_at,
        missing_since=media_file.missing_since,
    )


def _candidate_dto(candidate: Candidate) -> CandidateDTO:
    raw = candidate.raw_json or {}
    features = candidate.feature_json or {}
    return CandidateDTO(
        id=candidate.id,
        provider=cast(ProviderNameLiteral, candidate.provider),
        provider_id=candidate.provider_id,
        score=candidate.score,
        selected=candidate.selected,
        title=str(raw.get("title") or ""),
        year=raw.get("year") if isinstance(raw.get("year"), int) else None,
        overview=raw.get("overview") if isinstance(raw.get("overview"), str) else None,
        poster_url=raw.get("poster_url")
        if isinstance(raw.get("poster_url"), str)
        else None,
        reason=features.get("reason")
        if isinstance(features.get("reason"), str)
        else None,
    )


def _search_result_dto(result: CandidateData) -> ProviderSearchResultDTO:
    return ProviderSearchResultDTO(
        provider=cast(ProviderNameLiteral, result.provider),
        provider_id=result.provider_id,
        title=result.title,
        original_title=result.original_title,
        year=result.year,
        media_type=result.media_type.value,
        overview=result.overview,
        poster_url=result.poster_url,
        rating=result.rating,
    )


async def _get_library(db: AsyncSession, library_id: str) -> Library:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    return library


async def _get_item(db: AsyncSession, item_id: str) -> MediaItem:
    item = await db.get(MediaItem, item_id)
    if item is None:
        raise NotFoundError("条目不存在")
    return item


async def _detail(db: AsyncSession, item: MediaItem, library: Library) -> ItemDetailDTO:
    children = (
        await db.scalars(
            select(MediaItem)
            .where(
                MediaItem.parent_id == item.id,
                MediaItem.status != ItemStatus.MISSING.value,
            )
            .order_by(MediaItem.kind, MediaItem.season, MediaItem.episode_start)
        )
    ).all()
    files = (
        await db.scalars(
            select(MediaFile)
            .where(
                MediaFile.item_id == item.id,
                MediaFile.missing_since.is_(None),
            )
            .order_by(MediaFile.path)
        )
    ).all()
    candidates = (
        await db.scalars(
            select(Candidate)
            .where(Candidate.item_id == item.id)
            .order_by(Candidate.score.desc())
        )
    ).all()
    counts = await _counts_for_tops(db, [item])
    summary = _summary(item, library, counts)
    return ItemDetailDTO(
        **summary.model_dump(),
        metadata=_metadata(item),
        children=[_summary(child, library) for child in children],
        files=[_file_dto(media_file) for media_file in files],
        candidates=[_candidate_dto(candidate) for candidate in candidates],
        created_at=item.created_at,
    )


@router.get("", response_model=PageDTO[ItemSummaryDTO])
async def list_items(
    library_id: str = Query(...),
    kind: list[ItemKindLiteral] | None = Query(default=None),
    status_values: list[ItemStatusLiteral] | None = Query(default=None, alias="status"),
    parent_id: str | None = Query(default=None),
    include_children: bool = Query(default=False),
    include_missing: bool = Query(default=False),
    q: str | None = Query(default=None),
    sort: Literal["updated_desc", "confidence_asc", "title_asc"] = Query(
        default="updated_desc"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PageDTO[ItemSummaryDTO]:
    library = await _get_library(db, library_id)

    conditions = [MediaItem.library_id == library_id]
    if kind:
        conditions.append(MediaItem.kind.in_(list(kind)))
    elif not include_children and parent_id is None:
        conditions.append(MediaItem.kind.in_([ItemKind.MOVIE.value, ItemKind.TV.value]))
    if status_values:
        conditions.append(MediaItem.status.in_(list(status_values)))
    elif not include_missing:
        conditions.append(MediaItem.status != "missing")
    if parent_id is not None:
        conditions.append(MediaItem.parent_id == parent_id)
    if q:
        pattern = f"%{q}%"
        conditions.append(
            or_(
                MediaItem.parsed_title.ilike(pattern),
                MediaItem.source_path.ilike(pattern),
                func.json_extract(MediaItem.metadata_json, "$.title").ilike(pattern),
                func.json_extract(
                    MediaItem.metadata_json, "$.original_title"
                ).ilike(pattern),
                func.json_extract(MediaItem.metadata_json, "$.aliases").ilike(pattern),
            )
        )

    total = await db.scalar(
        select(func.count()).select_from(MediaItem).where(*conditions)
    )
    ordering: Any
    if sort == "confidence_asc":
        ordering = MediaItem.confidence.asc()
    elif sort == "title_asc":
        ordering = MediaItem.parsed_title.asc()
    else:
        ordering = MediaItem.updated_at.desc()
    rows = (
        await db.scalars(
            select(MediaItem)
            .where(*conditions)
            .order_by(ordering)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    counts = await _counts_for_tops(db, list(rows))
    return PageDTO(
        items=[_summary(item, library, counts) for item in rows],
        page=page,
        page_size=page_size,
        total=int(total or 0),
    )


@router.get("/{item_id}", response_model=ItemDetailDTO)
async def get_item(
    item_id: str,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> ItemDetailDTO:
    item = await _get_item(db, item_id)
    library = await _get_library(db, item.library_id)
    return await _detail(db, item, library)


@router.post("/{item_id}/ignore", response_model=ItemDetailDTO)
async def ignore_item(
    item_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ItemDetailDTO:
    item = await item_service.ignore_item(db, item_id)
    library = await _get_library(db, item.library_id)
    return await _detail(db, item, library)


@router.post("/{item_id}/restore", response_model=ItemDetailDTO)
async def restore_item(
    item_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ItemDetailDTO:
    item = await item_service.restore_item(db, item_id)
    library = await _get_library(db, item.library_id)
    return await _detail(db, item, library)


@router.delete("/{item_id}/cache", response_model=CacheDeleteDTO)
async def clear_item_cache(
    item_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> CacheDeleteDTO:
    result = await cache_service.clear_item_cache(db, item_id)
    return CacheDeleteDTO(
        deleted_items=result.deleted_items,
        deleted_overrides=result.deleted_overrides,
    )


@router.post("/{item_id}/rescrape", response_model=RunAcceptedDTO, status_code=202)
async def rescrape_item(
    item_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> RunAcceptedDTO:
    item = await _get_item(db, item_id)
    top = await item_service.top_item(db, item)
    if top.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
        raise ValidationError("重新刮削只支持 movie / tv")
    run = await run_service.create_run(
        db,
        library_id=top.library_id,
        scope_item_id=top.id,
        kind=RunKind.RESCRAPE.value,
        max_concurrent_runs=settings.max_concurrent_runs,
    )
    runner = request.app.state.runner
    if runner is not None:
        runner.wake()
    return run_accepted(run)


@router.post("/{item_id}/apply", response_model=ChangeSetAckDTO, status_code=202)
async def apply_item_operations(
    item_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    changeset, op_ids = await item_service.apply_item(db, item_id)
    changeset, effective_ids = await changeset_service.begin_apply(
        db, changeset_id=changeset.id, op_ids=op_ids
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_apply(changeset.id, effective_ids)
    return ChangeSetAckDTO(id=changeset.id, status="applying")


@router.post("/{item_id}/undo", response_model=ChangeSetAckDTO, status_code=202)
async def undo_item_operations(
    item_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    changeset, op_ids = await item_service.undo_item(db, item_id)
    changeset, effective_ids = await changeset_service.begin_undo(
        db, changeset_id=changeset.id, op_ids=op_ids
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_undo(changeset.id, effective_ids)
    return ChangeSetAckDTO(id=changeset.id, status="applying")


@router.post("/{item_id}/rename", response_model=ChangeSetAckDTO, status_code=202)
async def rename_item(
    item_id: str,
    payload: ItemRenameDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    changeset, op_ids = await item_service.rename_item(
        db, item_id, payload.target_path
    )
    changeset, effective_ids = await changeset_service.begin_apply(
        db, changeset_id=changeset.id, op_ids=op_ids
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_apply(changeset.id, effective_ids)
    return ChangeSetAckDTO(id=changeset.id, status="applying")


@router.get("/{item_id}/history", response_model=ItemHistoryDTO)
async def get_item_history(
    item_id: str,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> ItemHistoryDTO:
    item, related, entries, _total = await item_service.item_history(
        db, item_id, page=page, page_size=page_size
    )
    library = await _get_library(db, item.library_id)
    counts = await _counts_for_tops(db, related)
    return ItemHistoryDTO(
        items=[_summary(entry, library, counts) for entry in related],
        entries=[
            ItemHistoryEntryDTO(
                changeset=changeset_summary_to_dto(changeset),
                operations=[change_op_to_dto(operation) for operation in operations],
            )
            for changeset, operations in entries
        ],
    )


@router.post("/{item_id}/scan", response_model=RunAcceptedDTO, status_code=202)
async def scan_item(
    item_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> RunAcceptedDTO:
    item = await _get_item(db, item_id)
    if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
        raise ValidationError("单条目扫描只支持 movie / tv")
    run = await run_service.create_run(
        db,
        library_id=item.library_id,
        scope_item_id=item.id,
        max_concurrent_runs=settings.max_concurrent_runs,
    )
    runner = request.app.state.runner
    if runner is not None:
        runner.wake()
    return run_accepted(run)


@router.post("/{item_id}/match", response_model=ItemDetailDTO)
async def match_item(
    item_id: str,
    payload: ItemMatchDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ItemDetailDTO:
    item = await _get_item(db, item_id)
    if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
        raise ValidationError("只能对 movie / tv 条目人工匹配")
    library = await _get_library(db, item.library_id)

    secret = getattr(request.app.state, "secret_key", None)
    if not secret:
        raise AppError(code=ErrorCode.SECRET_KEY_MISSING)
    providers = await build_providers(
        request.app.state.database, SecretCipher(secret)
    )
    try:
        await Scraper(db, providers).manual_match(
            item, library, payload.provider, payload.provider_id
        )
        await db.commit()
    finally:
        await close_providers(providers)

    return await _detail(db, item, library)


@router.get("/{item_id}/search", response_model=list[ProviderSearchResultDTO])
async def search_item(
    item_id: str,
    request: Request,
    q: str = Query(min_length=1, max_length=100),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> list[ProviderSearchResultDTO]:
    item = await _get_item(db, item_id)
    top = await item_service.top_item(db, item)
    if top.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
        raise ValidationError("只能对 movie / tv 条目搜索")
    library = await _get_library(db, top.library_id)
    media_type = (
        MediaType.MOVIE
        if top.kind == ItemKind.MOVIE.value
        else MediaType(library.media_type)
    )
    keyword = q.strip()
    if not keyword:
        raise ValidationError("搜索关键词不能为空")

    secret = getattr(request.app.state, "secret_key", None)
    if not secret:
        raise AppError(code=ErrorCode.SECRET_KEY_MISSING)
    providers = await build_providers(
        request.app.state.database, SecretCipher(secret)
    )
    try:
        priority = list(library.provider_priority_json or [])
        ordered = [providers[name] for name in priority if name in providers]
        ordered.extend(
            provider for name, provider in providers.items() if name not in priority
        )
        supported = [
            provider for provider in ordered if media_type in provider.supported_types
        ]
        if not supported:
            raise NotFoundError("Provider 未配置")

        query = ScrapeQuery(titles=(keyword,), year=None, media_type=media_type)
        results: list[CandidateData] = []
        errors: list[str] = []
        succeeded = 0
        for provider in supported:
            try:
                found = await provider.search(query)
            except ProviderError as exc:
                errors.append(f"{provider.name}: {exc.message}")
                continue
            succeeded += 1
            results.extend(found)
        if succeeded == 0 and errors:
            raise ProviderError("；".join(errors))
    finally:
        await close_providers(providers)

    seen: set[tuple[str, str]] = set()
    unique: list[CandidateData] = []
    for result in results:
        key = (result.provider, result.provider_id)
        if key in seen:
            continue
        seen.add(key)
        unique.append(result)
    return [_search_result_dto(result) for result in unique]
