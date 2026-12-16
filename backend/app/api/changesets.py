"""Change set planning and operation editing."""

from typing import Any

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_db_session, require_csrf, require_user
from app.api.items import _counts_for_tops, _summary
from app.api.mappers import (
    change_op_to_dto,
    changeset_summary_to_dto,
    changeset_to_dto,
)
from app.api.schemas import (
    ChangeOpDTO,
    ChangeOpUpdateDTO,
    ChangeSetAckDTO,
    ChangeSetActionsDTO,
    ChangeSetCreateDTO,
    ChangeSetDTO,
    ChangeSetStatusLiteral,
    ChangeSetSummaryDTO,
    PageDTO,
)
from app.core.errors import AppError, ErrorCode, ValidationError
from app.db.models import ChangeSet, Library
from app.services import changeset_service, item_service

router = APIRouter(prefix="/api/changesets", tags=["changesets"])


async def _to_dto(
    db: AsyncSession, changeset: ChangeSet, operations: list[Any]
) -> ChangeSetDTO:
    library = await db.get(Library, changeset.library_id)
    if library is None:
        return changeset_to_dto(changeset, operations)
    related = await item_service.collect_related_items(
        db, [operation.item_id for operation in operations if operation.item_id]
    )
    counts = await _counts_for_tops(db, related)
    return changeset_to_dto(
        changeset,
        operations,
        [_summary(item, library, counts) for item in related],
    )


@router.post("", response_model=ChangeSetDTO, status_code=201)
async def create_changeset(
    payload: ChangeSetCreateDTO,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetDTO:
    changeset = await changeset_service.create_changeset(
        db,
        library_id=payload.library_id,
        item_ids=payload.item_ids,
        public_base_url=request.app.state.settings.public_base_url,
    )
    operations = await changeset_service.get_operations(db, changeset.id)
    manager = request.app.state.apply_manager
    if changeset.policy == "auto" and manager is not None:
        auto_ids = changeset_service.auto_operation_ids(operations)
        if auto_ids:
            try:
                changeset, effective_ids = await changeset_service.begin_apply(
                    db, changeset_id=changeset.id, op_ids=auto_ids
                )
            except AppError:
                pass
            else:
                manager.start_apply(changeset.id, effective_ids)
    return await _to_dto(db, changeset, operations)


@router.get("", response_model=PageDTO[ChangeSetSummaryDTO])
async def list_changesets(
    library_id: str | None = Query(default=None),
    status_values: list[ChangeSetStatusLiteral] | None = Query(
        default=None, alias="status"
    ),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PageDTO[ChangeSetSummaryDTO]:
    conditions = []
    if library_id is not None:
        conditions.append(ChangeSet.library_id == library_id)
    if status_values:
        conditions.append(ChangeSet.status.in_(list(status_values)))

    total = await db.scalar(
        select(func.count()).select_from(ChangeSet).where(*conditions)
    )
    rows = (
        await db.scalars(
            select(ChangeSet)
            .where(*conditions)
            .order_by(ChangeSet.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return PageDTO(
        items=[changeset_summary_to_dto(changeset) for changeset in rows],
        page=page,
        page_size=page_size,
        total=int(total or 0),
    )


@router.get("/{changeset_id}", response_model=ChangeSetDTO)
async def get_changeset(
    changeset_id: str,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetDTO:
    changeset = await changeset_service.get_changeset(db, changeset_id)
    operations = await changeset_service.get_operations(db, changeset.id)
    return await _to_dto(db, changeset, operations)


@router.patch(
    "/{changeset_id}/operations/{operation_id}", response_model=ChangeOpDTO
)
async def update_operation(
    changeset_id: str,
    operation_id: str,
    payload: ChangeOpUpdateDTO,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeOpDTO:
    fields = payload.model_fields_set
    if not fields:
        raise ValidationError("至少提供 target_path 或 enabled")
    operation = await changeset_service.update_operation(
        db,
        changeset_id=changeset_id,
        operation_id=operation_id,
        target_path=payload.target_path if "target_path" in fields else None,
        target_provided="target_path" in fields,
        enabled=payload.enabled if "enabled" in fields else None,
    )
    return change_op_to_dto(operation)


@router.post("/{changeset_id}/apply", response_model=ChangeSetAckDTO, status_code=202)
async def apply_changeset(
    changeset_id: str,
    request: Request,
    payload: ChangeSetActionsDTO | None = None,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    op_ids = payload.op_ids if payload is not None else None
    changeset, effective_ids = await changeset_service.begin_apply(
        db, changeset_id=changeset_id, op_ids=op_ids
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_apply(changeset.id, effective_ids)
    return ChangeSetAckDTO(id=changeset.id, status="applying")


@router.post("/{changeset_id}/retry", response_model=ChangeSetAckDTO, status_code=202)
async def retry_changeset(
    changeset_id: str,
    request: Request,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    changeset, op_ids = await changeset_service.retry_changeset(
        db, changeset_id=changeset_id
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_apply(changeset.id, op_ids)
    return ChangeSetAckDTO(id=changeset.id, status="applying")


@router.post("/{changeset_id}/undo", response_model=ChangeSetAckDTO, status_code=202)
async def undo_changeset(
    changeset_id: str,
    request: Request,
    payload: ChangeSetActionsDTO | None = None,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> ChangeSetAckDTO:
    op_ids = payload.op_ids if payload is not None else None
    changeset, effective_ids = await changeset_service.begin_undo(
        db, changeset_id=changeset_id, op_ids=op_ids
    )
    manager = request.app.state.apply_manager
    if manager is None:
        raise AppError(code=ErrorCode.INTERNAL_ERROR, message="执行器未启动")
    manager.start_undo(changeset.id, effective_ids)
    return ChangeSetAckDTO(id=changeset.id, status="undoing")
