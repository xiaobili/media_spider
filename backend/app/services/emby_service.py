"""Emby configuration storage and post-apply refresh (M4 Task 5).

The API key is stored encrypted under the ``emby`` settings row. Refreshes are
best-effort: any failure is logged as a warning and never reaches the apply
result.
"""

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.emby import EmbyClient
from app.core.crypto import SecretCipher
from app.core.secrets import get_secret_key
from app.db.models import Setting
from app.db.session import Database

logger = logging.getLogger(__name__)

SETTING_KEY = "emby"


@dataclass(slots=True)
class EmbyConfig:
    base_url: str | None = None
    api_key_enc: str | None = None
    library_mappings: list[dict[str, Any]] = field(default_factory=list)


def _normalize_mappings(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    mappings: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        library_id = item.get("library_id")
        emby_library = item.get("emby_library")
        if not isinstance(library_id, str) or not isinstance(emby_library, str):
            continue
        emby_item_id = item.get("emby_item_id")
        mappings.append(
            {
                "library_id": library_id,
                "emby_library": emby_library,
                "emby_item_id": emby_item_id
                if isinstance(emby_item_id, str) and emby_item_id
                else None,
            }
        )
    return mappings


async def load_config(db: AsyncSession) -> EmbyConfig:
    row = await db.get(Setting, SETTING_KEY)
    if row is None or not isinstance(row.value_json, dict):
        return EmbyConfig()
    value = row.value_json
    base_url = value.get("base_url")
    api_key_enc = value.get("api_key_enc")
    return EmbyConfig(
        base_url=base_url if isinstance(base_url, str) and base_url else None,
        api_key_enc=api_key_enc
        if isinstance(api_key_enc, str) and api_key_enc
        else None,
        library_mappings=_normalize_mappings(value.get("library_mappings")),
    )


async def save_config(db: AsyncSession, config: EmbyConfig) -> None:
    payload = {
        "base_url": config.base_url,
        "api_key_enc": config.api_key_enc,
        "library_mappings": config.library_mappings,
    }
    row = await db.get(Setting, SETTING_KEY)
    if row is None:
        db.add(Setting(key=SETTING_KEY, value_json=payload))
    else:
        row.value_json = payload
    await db.commit()


def decrypt_api_key(cipher: SecretCipher | None, config: EmbyConfig) -> str | None:
    if cipher is None or not config.api_key_enc:
        return None
    try:
        return cipher.decrypt(config.api_key_enc)
    except ValueError:
        return None


def _mapping_item_id(config: EmbyConfig, library_id: str) -> str | None:
    for mapping in config.library_mappings:
        if mapping.get("library_id") == library_id:
            item_id = mapping.get("emby_item_id")
            return item_id if isinstance(item_id, str) and item_id else None
    return None


async def refresh_after_apply(database: Database, library_id: str) -> None:
    """Refresh Emby after a successful apply; failures only log warnings."""
    try:
        async with database.session_factory() as db:
            config = await load_config(db)
        secret = get_secret_key()
        api_key = (
            decrypt_api_key(SecretCipher(secret), config) if secret else None
        )
        if not config.base_url or not api_key:
            return

        item_id = _mapping_item_id(config, library_id)
        async with EmbyClient(config.base_url, api_key) as client:
            if item_id:
                await client.refresh_item(item_id)
            else:
                await client.refresh_library()
    except Exception:
        logger.warning(
            "emby refresh failed",
            exc_info=True,
            extra={"event": "emby.refresh", "library_id": library_id},
        )
