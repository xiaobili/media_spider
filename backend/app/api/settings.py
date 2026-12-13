"""Settings endpoints. M1b exposes read-only general/provider/emby settings and
editable naming templates."""

import json
from typing import cast

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.emby import EmbyClient
from app.api.deps import (
    AuthContext,
    get_cipher,
    get_db_session,
    require_csrf,
    require_user,
)
from app.api.schemas import (
    CleanupSettingsDTO,
    EmbyLibraryMappingDTO,
    EmbyPathMappingDTO,
    EmbySettingsDTO,
    EmbySettingsUpdateDTO,
    GeneralSettingsDTO,
    LogLevelLiteral,
    MediaTypeLiteral,
    NamingTemplateDTO,
    NamingTemplateUpsertDTO,
    NotificationSettingsDTO,
    NotificationSettingsUpdateDTO,
    ProviderConfigDTO,
    ProviderConfigUpdateDTO,
    ProviderNameLiteral,
    SettingsDTO,
    SettingsTestDTO,
)
from app.core.config import Settings
from app.core.crypto import SecretCipher, mask_secret
from app.core.errors import ValidationError
from app.db.models import NamingTemplate, ProviderConfig
from app.domain.enums import MediaType, ProviderName
from app.services import emby_service, naming_service, notification_service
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


def _emby_dto(config: emby_service.EmbyConfig, cipher: SecretCipher | None) -> EmbySettingsDTO:
    api_key = emby_service.decrypt_api_key(cipher, config)
    return EmbySettingsDTO(
        base_url=config.base_url,
        api_key_configured=bool(config.api_key_enc),
        api_key_masked=mask_secret(api_key),
        library_mappings=[
            EmbyLibraryMappingDTO(
                library_id=mapping["library_id"],
                emby_library=mapping["emby_library"],
                emby_item_id=mapping["emby_item_id"],
            )
            for mapping in config.library_mappings
        ],
        path_mappings=[
            EmbyPathMappingDTO(
                source_prefix=mapping["source_prefix"],
                target_prefix=mapping["target_prefix"],
            )
            for mapping in config.path_mappings
        ],
    )


def _notification_dto(
    config: notification_service.NotificationConfig,
) -> NotificationSettingsDTO:
    return NotificationSettingsDTO(
        webhook_url=config.webhook_url,
        enabled=config.enabled,
        configured=notification_service.configured(config),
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

    emby_config = await emby_service.load_config(db)
    notification_config = await notification_service.load_config(db)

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
        emby=_emby_dto(emby_config, cipher),
        notifications=_notification_dto(notification_config),
    )


@router.put("/notifications", response_model=NotificationSettingsDTO)
async def put_notifications(
    payload: NotificationSettingsUpdateDTO,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> NotificationSettingsDTO:
    config = await notification_service.load_config(db)
    updates = payload.model_dump(exclude_unset=True)
    if "webhook_url" in updates:
        config.webhook_url = payload.webhook_url
    if "enabled" in updates and payload.enabled is not None:
        config.enabled = payload.enabled
    await notification_service.save_config(db, config)
    return _notification_dto(config)


@router.put("/emby", response_model=EmbySettingsDTO)
async def put_emby(
    payload: EmbySettingsUpdateDTO,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
    cipher: SecretCipher = Depends(get_cipher),
) -> EmbySettingsDTO:
    config = await emby_service.load_config(db)
    updates = payload.model_dump(exclude_unset=True)

    if "base_url" in updates:
        config.base_url = payload.base_url
    if "api_key" in updates:
        if payload.api_key is None:
            config.api_key_enc = None
        elif payload.api_key != "":
            config.api_key_enc = cipher.encrypt(payload.api_key)
    if "library_mappings" in updates and payload.library_mappings is not None:
        config.library_mappings = [
            mapping.model_dump() for mapping in payload.library_mappings
        ]
    if "path_mappings" in updates and payload.path_mappings is not None:
        config.path_mappings = [
            mapping.model_dump() for mapping in payload.path_mappings
        ]

    await emby_service.save_config(db, config)
    return _emby_dto(config, cipher)


@router.put("/providers", response_model=ProviderConfigDTO)
async def put_provider(
    payload: ProviderConfigUpdateDTO,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
    cipher: SecretCipher = Depends(get_cipher),
) -> ProviderConfigDTO:
    fields = payload.model_fields_set
    provider = ProviderName(payload.provider)
    if provider is ProviderName.TMDB and "token" in fields and payload.token:
        raise ValidationError("TMDB 使用 api_key / access_token，不接受 token")
    if provider is ProviderName.BANGUMI and "api_key" in fields and payload.api_key:
        raise ValidationError("Bangumi 使用 token，不接受 api_key")

    row = await db.scalar(
        select(ProviderConfig).where(ProviderConfig.provider == provider.value)
    )
    if row is None:
        row = ProviderConfig(
            provider=provider.value,
            enabled=False,
            priority=0,
        )
        db.add(row)
        await db.flush()

    if "enabled" in fields and payload.enabled is not None:
        row.enabled = payload.enabled
    if "priority" in fields and payload.priority is not None:
        row.priority = payload.priority

    credentials: dict[str, str] = {}
    if row.credentials_enc:
        try:
            credentials = json.loads(cipher.decrypt(row.credentials_enc))
        except (ValueError, json.JSONDecodeError):
            credentials = {}

    def apply_secret(name: str, value: str | None) -> None:
        if value is None:
            credentials.pop(name, None)
        elif value != "":
            credentials[name] = value

    if provider is ProviderName.TMDB:
        if "api_key" in fields:
            apply_secret("api_key", payload.api_key)
        if "access_token" in fields:
            apply_secret("access_token", payload.access_token)
    else:
        if "token" in fields:
            apply_secret("token", payload.token)
        if "access_token" in fields:
            apply_secret("token", payload.access_token)

    row.credentials_enc = (
        cipher.encrypt(json.dumps(credentials, ensure_ascii=False))
        if credentials
        else None
    )
    await db.commit()
    return _provider_dto(provider, row, cipher)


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


@router.delete("/templates/{template_id}", status_code=204)
async def delete_template(
    template_id: str,
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> Response:
    await naming_service.delete_template(db, template_id)
    return Response(status_code=204)


@router.post("/emby/test", response_model=SettingsTestDTO)
async def test_emby(
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
    cipher: SecretCipher = Depends(get_cipher),
) -> SettingsTestDTO:
    config = await emby_service.load_config(db)
    api_key = emby_service.decrypt_api_key(cipher, config)
    if not config.base_url or not api_key:
        return SettingsTestDTO(ok=False, message="未配置 Emby 地址或 API Key")
    try:
        async with EmbyClient(config.base_url, api_key) as client:
            latency = await client.ping()
    except Exception as exc:
        return SettingsTestDTO(ok=False, message=str(exc) or exc.__class__.__name__)
    return SettingsTestDTO(ok=True, message=f"连接成功（{latency} ms）")


@router.post("/notifications/test", response_model=SettingsTestDTO)
async def test_notifications(
    context: AuthContext = Depends(require_csrf),
    db: AsyncSession = Depends(get_db_session),
) -> SettingsTestDTO:
    config = await notification_service.load_config(db)
    ok, message = await notification_service.send_test(config)
    return SettingsTestDTO(ok=ok, message=message)
