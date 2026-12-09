"""Settings endpoints. M1b exposes read-only general/provider/emby settings and
editable naming templates."""

import json
from typing import cast

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import AuthContext, get_db_session, require_csrf, require_user
from app.api.schemas import (
    CleanupSettingsDTO,
    EmbySettingsDTO,
    GeneralSettingsDTO,
    LogLevelLiteral,
    MediaTypeLiteral,
    NamingTemplateDTO,
    NamingTemplateUpsertDTO,
    ProviderConfigDTO,
    ProviderNameLiteral,
    SettingsDTO,
)
from app.core.config import Settings
from app.core.crypto import SecretCipher, mask_secret
from app.db.models import NamingTemplate, ProviderConfig
from app.domain.enums import MediaType, ProviderName
from app.services import naming_service
from app.services.naming_service import TemplateInput

router = APIRouter(prefix="/api/settings", tags=["settings"])

_LOG_LEVELS: set[str] = {"debug", "info", "warn", "error"}
_PROVIDER_ORDER = (ProviderName.TMDB, ProviderName.BANGUMI)


def _template_dto(row: NamingTemplate) -> NamingTemplateDTO:
    return NamingTemplateDTO(
        id=row.id,
        name=row.name,
        media_type=cast(MediaTypeLiteral, row.media_type),
        template=row.template,
        is_default=row.is_default,
    )


def _provider_dto(
    provider: ProviderName,
    row: ProviderConfig | None,
    cipher: SecretCipher | None,
) -> ProviderConfigDTO:
    if row is None:
        return ProviderConfigDTO(
            provider=provider.value,
            enabled=False,
            priority=0,
            credentials_configured=False,
            credentials_masked=None,
        )

    configured = bool(row.credentials_enc)
    masked: str | None = None
    if row.credentials_enc and cipher is not None:
        try:
            credentials = json.loads(cipher.decrypt(row.credentials_enc))
            secret = (
                credentials.get("api_key")
                or credentials.get("access_token")
                or credentials.get("token")
            )
            masked = mask_secret(secret) if isinstance(secret, str) else None
        except (ValueError, json.JSONDecodeError):
            masked = None
    return ProviderConfigDTO(
        provider=cast(ProviderNameLiteral, row.provider),
        enabled=row.enabled,
        priority=row.priority,
        credentials_configured=configured,
        credentials_masked=masked,
    )


@router.get("", response_model=SettingsDTO)
async def get_settings(
    request: Request,
    context: AuthContext = Depends(require_user),
    db: AsyncSession = Depends(get_db_session),
) -> SettingsDTO:
    settings: Settings = request.app.state.settings
    await naming_service.ensure_default_templates(db)
    templates = await naming_service.list_templates(db)

    rows = (await db.scalars(select(ProviderConfig))).all()
    by_provider = {row.provider: row for row in rows}
    secret = getattr(request.app.state, "secret_key", None)
    cipher = SecretCipher(secret) if secret else None
    providers = [
        _provider_dto(provider, by_provider.get(provider.value), cipher)
        for provider in _PROVIDER_ORDER
    ]

    log_level = settings.log_level.lower()
    if log_level not in _LOG_LEVELS:
        log_level = "info"

    return SettingsDTO(
        general=GeneralSettingsDTO(
            log_level=cast(LogLevelLiteral, log_level),
            tz=settings.tz,
            cleanup=CleanupSettingsDTO(
                log_retention_runs=100,
                backup_retention_days=30,
                backup_retention_bytes=2 * 1024 * 1024 * 1024,
            ),
        ),
        providers=providers,
        templates=[_template_dto(row) for row in templates],
        emby=EmbySettingsDTO(
            base_url=None,
            api_key_configured=False,
            api_key_masked=None,
            library_mappings=[],
        ),
    )


@router.put("/templates", response_model=list[NamingTemplateDTO])
async def put_templates(
    payload: list[NamingTemplateUpsertDTO],
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> list[NamingTemplateDTO]:
    rows = await naming_service.upsert_templates(
        db,
        [
            TemplateInput(
                id=item.id,
                name=item.name,
                media_type=MediaType(item.media_type),
                template=item.template,
                is_default=item.is_default,
            )
            for item in payload
        ],
    )
    return [_template_dto(row) for row in rows]
