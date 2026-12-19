"""Library CRUD, statistics and endpoint path testing."""

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import (
    AuthContext,
    get_db_session,
    get_settings,
    require_csrf,
    require_user,
)
from app.api.mappers import run_accepted
from app.api.schemas import (
    CacheDeleteDTO,
    LibraryCreateDTO,
    LibraryDTO,
    LibraryRunCreateDTO,
    LibraryScheduleDTO,
    LibraryStatsDTO,
    LibraryTestDTO,
    LibraryUpdateDTO,
    PageDTO,
    RunAcceptedDTO,
    ScanOptionsDTO,
    StrmOptionsDTO,
)
from app.core.config import Settings
from app.core.errors import NotFoundError, ValidationError
from app.db.models import Endpoint, Library, NamingTemplate
from app.domain.enums import MediaType
from app.services import cache_service, library_service, run_service
from app.services.library_service import LibraryStats

router = APIRouter(prefix="/api/libraries", tags=["libraries"])


def _sync_scheduler(request: Request, library: Library) -> None:
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        scheduler.sync_library(library)


def library_to_dto(library: Library, stats: LibraryStats) -> LibraryDTO:
    try:
        scan_options = ScanOptionsDTO.model_validate(library.scan_options_json or {})
    except PydanticValidationError:
        scan_options = ScanOptionsDTO()
    try:
        strm_options = StrmOptionsDTO.model_validate(library.strm_options_json or {})
    except PydanticValidationError:
        strm_options = StrmOptionsDTO()
    try:
        schedule = LibraryScheduleDTO.model_validate(library.schedule_json or {})
    except PydanticValidationError:
        schedule = LibraryScheduleDTO()

    return LibraryDTO(
        id=library.id,
        name=library.name,
        endpoint_id=library.endpoint_id,
        root_path=library.root_path,
        media_type=MediaType(library.media_type).value,
        naming_template_id=library.naming_template_id,
        provider_priority=list(library.provider_priority_json or []),
        apply_policy=library.apply_policy,
        auto_threshold=library.auto_threshold,
        review_threshold=library.review_threshold,
        write_concurrency=library.write_concurrency,
        scan_options=scan_options,
        strm_options=strm_options,
        schedule=schedule,
        enabled=library.enabled,
        stats=LibraryStatsDTO(
            item_count=stats.item_count,
            review_count=stats.review_count,
            missing_count=stats.missing_count,
            last_run_at=stats.last_run_at,
            last_run_status=stats.last_run_status,
        ),
        created_at=library.created_at,
        updated_at=library.updated_at,
    )


async def _get_library(db: AsyncSession, library_id: str) -> Library:
    library = await db.get(Library, library_id)
    if library is None:
        raise NotFoundError("媒体库不存在")
    return library


async def _ensure_endpoint(db: AsyncSession, endpoint_id: str) -> Endpoint:
    endpoint = await db.get(Endpoint, endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")
    return endpoint


async def _ensure_template(db: AsyncSession, template_id: str | None) -> None:
    if template_id is None:
        return
    if await db.get(NamingTemplate, template_id) is None:
        raise NotFoundError("命名模板不存在")


@router.get("", response_model=PageDTO[LibraryDTO])
async def list_libraries(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PageDTO[LibraryDTO]:
    total = await db.scalar(select(func.count()).select_from(Library))
    rows = (
        await db.scalars(
            select(Library)
            .order_by(Library.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = [
        library_to_dto(library, await library_service.library_stats(db, library.id))
        for library in rows
    ]
    return PageDTO(items=items, page=page, page_size=page_size, total=int(total or 0))


@router.post("", response_model=LibraryDTO, status_code=201)
async def create_library(
    payload: LibraryCreateDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> LibraryDTO:
    await _ensure_endpoint(db, payload.endpoint_id)
    await _ensure_template(db, payload.naming_template_id)

    library = Library(
        name=payload.name,
        endpoint_id=payload.endpoint_id,
        root_path=payload.root_path,
        media_type=payload.media_type,
        naming_template_id=payload.naming_template_id,
        provider_priority_json=list(payload.provider_priority),
        apply_policy=payload.apply_policy,
        auto_threshold=payload.auto_threshold,
        review_threshold=payload.review_threshold,
        write_concurrency=payload.write_concurrency,
        scan_options_json=payload.scan_options.model_dump(),
        strm_options_json=payload.strm_options.model_dump(),
        schedule_json=payload.schedule.model_dump(),
        enabled=payload.enabled,
    )
    db.add(library)
    await db.commit()
    _sync_scheduler(request, library)
    stats = await library_service.library_stats(db, library.id)
    return library_to_dto(library, stats)


@router.get("/{library_id}", response_model=LibraryDTO)
async def get_library(
    library_id: str,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> LibraryDTO:
    library = await _get_library(db, library_id)
    stats = await library_service.library_stats(db, library.id)
    return library_to_dto(library, stats)


@router.patch("/{library_id}", response_model=LibraryDTO)
async def update_library(
    library_id: str,
    payload: LibraryUpdateDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> LibraryDTO:
    library = await _get_library(db, library_id)
    fields = payload.model_fields_set

    if "name" in fields and payload.name is not None:
        library.name = payload.name
    if "root_path" in fields and payload.root_path is not None:
        library.root_path = payload.root_path
    if "naming_template_id" in fields:
        await _ensure_template(db, payload.naming_template_id)
        library.naming_template_id = payload.naming_template_id
    if "provider_priority" in fields and payload.provider_priority is not None:
        library.provider_priority_json = list(payload.provider_priority)
    if "apply_policy" in fields and payload.apply_policy is not None:
        library.apply_policy = payload.apply_policy
    if "auto_threshold" in fields and payload.auto_threshold is not None:
        library.auto_threshold = payload.auto_threshold
    if "review_threshold" in fields and payload.review_threshold is not None:
        library.review_threshold = payload.review_threshold
    if "write_concurrency" in fields and payload.write_concurrency is not None:
        library.write_concurrency = payload.write_concurrency
    if "scan_options" in fields and payload.scan_options is not None:
        library.scan_options_json = payload.scan_options.model_dump()
    if "strm_options" in fields and payload.strm_options is not None:
        library.strm_options_json = payload.strm_options.model_dump()
    if "schedule" in fields and payload.schedule is not None:
        library.schedule_json = payload.schedule.model_dump()
    if "enabled" in fields and payload.enabled is not None:
        library.enabled = payload.enabled

    if library.auto_threshold < library.review_threshold:
        raise ValidationError("auto_threshold 必须 >= review_threshold")

    await db.commit()
    if {"schedule", "enabled"} & fields:
        _sync_scheduler(request, library)
    stats = await library_service.library_stats(db, library.id)
    return library_to_dto(library, stats)


@router.delete("/{library_id}", status_code=204)
async def delete_library(
    library_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    library = await _get_library(db, library_id)
    await db.delete(library)
    await db.commit()
    scheduler = getattr(request.app.state, "scheduler", None)
    if scheduler is not None:
        scheduler.remove_library(library_id)
    return Response(status_code=204)


@router.delete("/{library_id}/cache", response_model=CacheDeleteDTO)
async def clear_library_cache(
    library_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> CacheDeleteDTO:
    result = await cache_service.clear_library_cache(db, library_id)
    return CacheDeleteDTO(
        deleted_items=result.deleted_items,
        deleted_overrides=result.deleted_overrides,
    )


@router.post("/{library_id}/test", response_model=LibraryTestDTO)
async def test_library(
    library_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> LibraryTestDTO:
    library = await _get_library(db, library_id)
    endpoint = await _ensure_endpoint(db, library.endpoint_id)
    ok, latency_ms, message = await library_service.test_library(library, endpoint)
    return LibraryTestDTO(ok=ok, latency_ms=latency_ms, message=message)


@router.post("/{library_id}/runs", response_model=RunAcceptedDTO, status_code=202)
async def create_library_run(
    library_id: str,
    payload: LibraryRunCreateDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    settings: Settings = Depends(get_settings),
    db: AsyncSession = Depends(get_db_session),
) -> RunAcceptedDTO:
    await _get_library(db, library_id)
    run = await run_service.create_run(
        db,
        library_id=library_id,
        scan_mode=payload.scan_mode,
        scope_item_id=payload.scope_item_id,
        max_concurrent_runs=settings.max_concurrent_runs,
    )
    runner = request.app.state.runner
    if runner is not None:
        runner.wake()
    return run_accepted(run)
