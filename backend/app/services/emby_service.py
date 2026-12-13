"""Emby/Jellyfin configuration storage and post-apply refresh (M4 Task 5).

The API key is stored encrypted under the ``emby`` settings row. Refreshes are
best-effort: any failure is logged as a warning and never reaches the apply
result.

After an apply, the service asks Jellyfin to refresh the mapped library root
with its "scan new and updated files" semantics (``POST /Items/{id}/Refresh``
with ``Default`` modes and ``Recursive=true``). That request queues immediately;
the path-level ``/Library/Media/Updated`` feed and a full ``/Library/Refresh``
are only fallbacks when no library can be located.
"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import build_endpoint_path
from app.adapters.emby import EmbyClient, MediaUpdate, UpdateType, VirtualFolder
from app.core.crypto import SecretCipher
from app.core.secrets import get_secret_key
from app.db.models import ChangeOp, Endpoint, Library, Setting
from app.db.session import Database

logger = logging.getLogger(__name__)

SETTING_KEY = "emby"


@dataclass(slots=True)
class EmbyConfig:
    base_url: str | None = None
    api_key_enc: str | None = None
    library_mappings: list[dict[str, Any]] = field(default_factory=list)
    path_mappings: list[dict[str, str]] = field(default_factory=list)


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


def _normalize_path_mappings(value: Any) -> list[dict[str, str]]:
    if not isinstance(value, list):
        return []
    mappings: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        source = item.get("source_prefix")
        target = item.get("target_prefix")
        if not isinstance(source, str) or not isinstance(target, str):
            continue
        source = source.rstrip("/") or "/"
        target = target.rstrip("/") or "/"
        mappings.append({"source_prefix": source, "target_prefix": target})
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
        path_mappings=_normalize_path_mappings(value.get("path_mappings")),
    )


async def save_config(db: AsyncSession, config: EmbyConfig) -> None:
    payload = {
        "base_url": config.base_url,
        "api_key_enc": config.api_key_enc,
        "library_mappings": config.library_mappings,
        "path_mappings": config.path_mappings,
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


def _mapping_for(
    config: EmbyConfig, library_id: str
) -> dict[str, Any] | None:
    for mapping in config.library_mappings:
        if mapping.get("library_id") == library_id:
            return mapping
    return None


def _mapping_item_id(config: EmbyConfig, library_id: str) -> str | None:
    mapping = _mapping_for(config, library_id)
    if mapping is None:
        return None
    item_id = mapping.get("emby_item_id")
    return item_id if isinstance(item_id, str) and item_id else None


def _map_path(path: str, mappings: list[dict[str, str]]) -> str:
    """Translate a MediaSpider path prefix into Jellyfin's mount prefix."""
    for mapping in sorted(
        mappings, key=lambda item: len(item["source_prefix"]), reverse=True
    ):
        source = mapping["source_prefix"].rstrip("/") or "/"
        target = mapping["target_prefix"].rstrip("/")
        if source == "/":
            continue
        if path == source:
            return target or "/"
        if path.startswith(source + "/"):
            return target + path[len(source) :]
    return path


def _local_physical_path(
    endpoint: Endpoint, root_path: str, logical_path: str
) -> str | None:
    """Return the absolute path Jellyfin can see, or ``None`` for remote stores.

    Only local endpoints exist on Jellyfin's filesystem. OpenList paths are
    logical names inside the storage provider, so reporting them would make
    the server scan nothing.
    """
    if endpoint.kind != "local" or not endpoint.base_url:
        return None
    adapter_path = build_endpoint_path(endpoint.root_path, root_path, logical_path)
    return str(Path(endpoint.base_url) / adapter_path.lstrip("/"))


def _context(
    value: Any, library: Library
) -> tuple[str, str]:
    context = value if isinstance(value, dict) else {}
    endpoint_id = context.get("endpoint_id")
    root_path = context.get("root_path")
    return (
        endpoint_id if isinstance(endpoint_id, str) else library.endpoint_id,
        root_path if isinstance(root_path, str) else library.root_path,
    )


async def collect_media_updates(
    db: AsyncSession,
    *,
    library_id: str,
    changeset_id: str,
    path_mappings: list[dict[str, str]] | None = None,
) -> list[MediaUpdate]:
    """Build Jellyfin path updates from the applied operations of a changeset."""
    library = await db.get(Library, library_id)
    if library is None:
        return []
    operations = (
        await db.scalars(
            select(ChangeOp)
            .where(
                ChangeOp.changeset_id == changeset_id,
                ChangeOp.status == "applied",
            )
            .order_by(ChangeOp.created_at, ChangeOp.id)
        )
    ).all()
    if not operations:
        return []

    endpoint_ids = {library.endpoint_id}
    for operation in operations:
        payload = operation.payload_json or {}
        for key in ("source", "target"):
            endpoint_id, _ = _context(payload.get(key), library)
            endpoint_ids.add(endpoint_id)
    endpoints = {
        endpoint.id: endpoint
        for endpoint in (
            await db.scalars(select(Endpoint).where(Endpoint.id.in_(endpoint_ids)))
        ).all()
    }

    mappings = path_mappings or []
    updates: list[MediaUpdate] = []
    seen: set[tuple[str, str]] = set()

    def add(
        logical_path: str | None, target: Any, update_type: UpdateType
    ) -> None:
        if not isinstance(logical_path, str):
            return
        endpoint_id, root_path = _context(target, library)
        endpoint = endpoints.get(endpoint_id)
        if endpoint is None:
            return
        physical = _local_physical_path(endpoint, root_path, logical_path)
        if physical is None:
            return
        physical = _map_path(physical, mappings)
        key = (physical, update_type)
        if key in seen:
            return
        seen.add(key)
        updates.append(MediaUpdate(path=physical, update_type=update_type))

    for operation in operations:
        payload = operation.payload_json or {}
        if operation.kind in ("rename", "move"):
            add(operation.source_path, payload.get("source"), "Deleted")
            add(operation.target_path, payload.get("target"), "Created")
        elif operation.kind in ("upload", "write_text"):
            add(operation.target_path, payload.get("target"), "Modified")
    return updates


async def _resolve_virtual_folder_item_id(
    client: EmbyClient,
    config: EmbyConfig,
    library_id: str,
    *,
    folders: list[VirtualFolder] | None = None,
) -> str | None:
    mapping = _mapping_for(config, library_id)
    if mapping is None:
        return None
    name = mapping.get("emby_library")
    if not isinstance(name, str) or not name.strip():
        return None
    if folders is None:
        try:
            folders = await client.list_virtual_folders()
        except Exception:
            logger.warning(
                "emby virtual folder lookup failed",
                exc_info=True,
                extra={"event": "emby.virtual_folders", "library_id": library_id},
            )
            return None
    wanted = name.strip().casefold()
    for folder in folders:
        if folder.name and folder.name.strip().casefold() == wanted:
            return folder.item_id
    return None


async def refresh_after_apply(
    database: Database,
    library_id: str,
    *,
    changeset_id: str | None = None,
) -> None:
    """Refresh Emby/Jellyfin after a successful apply; failures only log."""
    try:
        async with database.session_factory() as db:
            config = await load_config(db)
        secret = get_secret_key()
        api_key = (
            decrypt_api_key(SecretCipher(secret), config) if secret else None
        )
        if not config.base_url or not api_key:
            return

        async with EmbyClient(config.base_url, api_key) as client:
            # ``/Items/{id}/Refresh`` queues immediately. ``/Library/Media/
            # Updated`` only feeds Jellyfin's realtime monitor and therefore
            # waits for ``LibraryMonitorDelay`` (60s by default) before doing
            # anything, so it is a fallback rather than the primary path.
            item_id = _mapping_item_id(config, library_id)
            if item_id is None:
                item_id = await _resolve_virtual_folder_item_id(
                    client, config, library_id
                )
            if item_id:
                await client.refresh_item(item_id)
                logger.info(
                    "emby item refreshed",
                    extra={
                        "event": "emby.item_refresh",
                        "library_id": library_id,
                        "item_id": item_id,
                    },
                )
                return
            updates: list[MediaUpdate] = []
            if changeset_id:
                async with database.session_factory() as db:
                    updates = await collect_media_updates(
                        db,
                        library_id=library_id,
                        changeset_id=changeset_id,
                        path_mappings=config.path_mappings,
                    )
            if updates:
                await client.notify_media_updated(updates)
                logger.info(
                    "emby media updated",
                    extra={
                        "event": "emby.media_updated",
                        "library_id": library_id,
                        "updates": len(updates),
                    },
                )
                return
            await client.refresh_library()
            logger.info(
                "emby library refresh requested",
                extra={"event": "emby.library_refresh", "library_id": library_id},
            )
    except Exception:
        logger.warning(
            "emby refresh failed",
            exc_info=True,
            extra={"event": "emby.refresh", "library_id": library_id},
        )
