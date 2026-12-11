"""Endpoint CRUD and capability probing."""

import json
from dataclasses import asdict
from typing import Literal, cast

from fastapi import APIRouter, Depends, Query, Response
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_cipher, get_db_session, require_csrf, require_user
from app.api.schemas import (
    EndpointBrowseDTO,
    EndpointCapabilitiesDTO,
    EndpointCreateDTO,
    EndpointDTO,
    EndpointKindLiteral,
    EndpointTestDTO,
    EndpointUpdateDTO,
    PageDTO,
    PathBrowseDTO,
    PathEntryDTO,
)
from app.core.crypto import SecretCipher
from app.core.errors import AppError, ConflictError, NotFoundError
from app.db.models import Endpoint, Library
from app.services import endpoint_service, path_browse_service

router = APIRouter(prefix="/api/endpoints", tags=["endpoints"])


def _capabilities_dto(
    capabilities_json: dict[str, object] | None,
) -> EndpointCapabilitiesDTO | None:
    if not capabilities_json:
        return None
    try:
        return EndpointCapabilitiesDTO.model_validate(capabilities_json)
    except PydanticValidationError:
        return None


def endpoint_to_dto(endpoint: Endpoint) -> EndpointDTO:
    return EndpointDTO(
        id=endpoint.id,
        name=endpoint.name,
        kind=cast(EndpointKindLiteral, endpoint.kind),
        base_url=endpoint.base_url,
        root_path=endpoint.root_path,
        credentials_configured=bool(endpoint.credentials_enc),
        enabled=endpoint.enabled,
        capabilities=_capabilities_dto(endpoint.capabilities_json),
        capabilities_checked_at=endpoint.capabilities_checked_at,
        created_at=endpoint.created_at,
        updated_at=endpoint.updated_at,
    )


async def _get_endpoint(db: AsyncSession, endpoint_id: str) -> Endpoint:
    endpoint = await db.get(Endpoint, endpoint_id)
    if endpoint is None:
        raise NotFoundError("端点不存在")
    return endpoint


def _encrypt_credentials(cipher: SecretCipher, credentials: dict[str, str]) -> str:
    return cipher.encrypt(json.dumps(credentials, ensure_ascii=False, sort_keys=True))


def _path_browse_dto(result: path_browse_service.PathPage) -> PathBrowseDTO:
    return PathBrowseDTO(
        path=result.path,
        parent=result.parent,
        entries=[PathEntryDTO(name=entry.name, path=entry.path) for entry in result.entries],
        page=result.page,
        page_size=result.page_size,
        total=result.total,
    )


@router.get("", response_model=PageDTO[EndpointDTO])
async def list_endpoints(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PageDTO[EndpointDTO]:
    total = await db.scalar(select(func.count()).select_from(Endpoint))
    rows = (
        await db.scalars(
            select(Endpoint)
            .order_by(Endpoint.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return PageDTO(
        items=[endpoint_to_dto(endpoint) for endpoint in rows],
        page=page,
        page_size=page_size,
        total=int(total or 0),
    )


@router.post("/browse", response_model=PathBrowseDTO)
async def browse_draft_endpoint(
    payload: EndpointBrowseDTO,
    context: AuthContext = Depends(require_csrf),
) -> PathBrowseDTO:
    """List directories for an endpoint that has not been saved yet."""
    result = await path_browse_service.browse_draft(
        kind=payload.kind,
        base_url=payload.base_url,
        credentials=payload.credentials,
        path=payload.path,
        page=payload.page,
        page_size=payload.page_size,
    )
    return _path_browse_dto(result)


@router.get("/{endpoint_id}/browse", response_model=PathBrowseDTO)
async def browse_endpoint_directories(
    endpoint_id: str,
    path: str = Query(default="/"),
    scope: Literal["endpoint", "storage"] = Query(default="endpoint"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=1000),
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> PathBrowseDTO:
    endpoint = await _get_endpoint(db, endpoint_id)
    result = await path_browse_service.browse_endpoint(
        endpoint,
        scope=scope,
        path=path,
        page=page,
        page_size=page_size,
    )
    return _path_browse_dto(result)


@router.post("", response_model=EndpointDTO, status_code=201)
async def create_endpoint(
    payload: EndpointCreateDTO,
    context: AuthContext = Depends(require_csrf),
    cipher: SecretCipher = Depends(get_cipher),
    db: AsyncSession = Depends(get_db_session),
) -> EndpointDTO:
    endpoint = Endpoint(
        name=payload.name,
        kind=payload.kind,
        base_url=payload.base_url,
        root_path=payload.root_path,
        enabled=payload.enabled,
    )
    if payload.credentials is not None:
        endpoint.credentials_enc = _encrypt_credentials(cipher, payload.credentials)
    db.add(endpoint)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("端点名称已存在") from exc

    try:
        capabilities, _ = await endpoint_service.probe(endpoint)
    except (AppError, OSError):
        pass
    else:
        endpoint_service.store_capabilities(endpoint, capabilities)
        await db.commit()
    return endpoint_to_dto(endpoint)


@router.get("/{endpoint_id}", response_model=EndpointDTO)
async def get_endpoint(
    endpoint_id: str,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> EndpointDTO:
    return endpoint_to_dto(await _get_endpoint(db, endpoint_id))


@router.patch("/{endpoint_id}", response_model=EndpointDTO)
async def update_endpoint(
    endpoint_id: str,
    payload: EndpointUpdateDTO,
    context: AuthContext = Depends(require_csrf),
    cipher: SecretCipher = Depends(get_cipher),
    db: AsyncSession = Depends(get_db_session),
) -> EndpointDTO:
    endpoint = await _get_endpoint(db, endpoint_id)
    fields = payload.model_fields_set

    if "name" in fields and payload.name is not None:
        endpoint.name = payload.name
    if "base_url" in fields:
        endpoint.base_url = payload.base_url
    if "root_path" in fields and payload.root_path is not None:
        endpoint.root_path = payload.root_path
    if "enabled" in fields and payload.enabled is not None:
        endpoint.enabled = payload.enabled
    if "credentials" in fields:
        endpoint.credentials_enc = (
            _encrypt_credentials(cipher, payload.credentials)
            if payload.credentials is not None
            else None
        )

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise ConflictError("端点名称已存在") from exc
    return endpoint_to_dto(endpoint)


@router.delete("/{endpoint_id}", status_code=204)
async def delete_endpoint(
    endpoint_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    endpoint = await _get_endpoint(db, endpoint_id)
    references = await db.scalar(
        select(func.count()).select_from(Library).where(Library.endpoint_id == endpoint_id)
    )
    if references:
        raise ConflictError("端点仍被媒体库引用")
    await db.delete(endpoint)
    await db.commit()
    return Response(status_code=204)


@router.post("/{endpoint_id}/test", response_model=EndpointTestDTO)
async def test_endpoint(
    endpoint_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> EndpointTestDTO:
    endpoint = await _get_endpoint(db, endpoint_id)
    ok, latency_ms, capabilities, message = await endpoint_service.test_endpoint(db, endpoint)
    return EndpointTestDTO(
        ok=ok,
        latency_ms=latency_ms,
        capabilities=EndpointCapabilitiesDTO.model_validate(asdict(capabilities))
        if capabilities is not None
        else None,
        message=message,
    )


@router.post("/{endpoint_id}/refresh-capabilities", response_model=EndpointCapabilitiesDTO)
async def refresh_capabilities(
    endpoint_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> EndpointCapabilitiesDTO:
    endpoint = await _get_endpoint(db, endpoint_id)
    capabilities, _ = await endpoint_service.probe(endpoint)
    endpoint_service.store_capabilities(endpoint, capabilities)
    await db.commit()
    return EndpointCapabilitiesDTO.model_validate(asdict(capabilities))
