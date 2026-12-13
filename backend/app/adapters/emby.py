"""Minimal Emby/Jellyfin client used for post-apply refreshes (M4 Task 5).

The client follows the Jellyfin OpenAPI contract:

- ``POST /Library/Media/Updated`` reports the exact files an external writer
  changed, so the server can process those paths without a full library scan.
- ``POST /Items/{itemId}/Refresh`` refreshes one item. Its ``*RefreshMode``
  parameters default to ``None`` server-side, so we always ask for ``Default``
  metadata *and* image refreshes with ``Recursive=true``, mirroring the web
  UI's "scan new and updated files" action.
- ``GET /Library/VirtualFolders`` resolves a configured library name to its
  ``ItemId``, removing the need to paste an ItemId into settings.
"""

import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import quote

import httpx

DEFAULT_TIMEOUT_SECONDS = 5.0

UpdateType = Literal["Created", "Modified", "Deleted"]


@dataclass(frozen=True, slots=True)
class MediaUpdate:
    """One changed path as reported to ``/Library/Media/Updated``."""

    path: str
    update_type: UpdateType


@dataclass(frozen=True, slots=True)
class VirtualFolder:
    name: str | None
    item_id: str | None
    locations: tuple[str, ...]


class EmbyClient:
    """Short-timeout Emby REST client; callers own failure handling."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    @property
    def _headers(self) -> dict[str, str]:
        # Jellyfin's documented scheme is the Authorization header and newer
        # releases reject X-Emby-Token; Emby accepts both. Sending both keeps
        # one client working against either server.
        return {
            "Authorization": f'MediaBrowser Token="{self.api_key}"',
            "X-Emby-Token": self.api_key,
        }

    async def refresh_item(
        self,
        item_id: str,
        *,
        metadata_refresh_mode: str = "Default",
        image_refresh_mode: str = "Default",
        recursive: bool = True,
        replace_all_metadata: bool = False,
        replace_all_images: bool = False,
        regenerate_trickplay: bool = False,
    ) -> None:
        """Refresh one item, mirroring Jellyfin's "scan new/updated files".

        Jellyfin web sends ``Recursive=true`` with ``Default`` metadata and image
        modes for its "Scan for new and updated files" action. On a library
        root this refreshes metadata and validates its children, which is what
        discovers new and modified files.
        """
        await self._post(
            f"/Items/{quote(item_id, safe='')}/Refresh",
            params={
                "metadataRefreshMode": metadata_refresh_mode,
                "imageRefreshMode": image_refresh_mode,
                "Recursive": _bool(recursive),
                "replaceAllMetadata": _bool(replace_all_metadata),
                "replaceAllImages": _bool(replace_all_images),
                "regenerateTrickplay": _bool(regenerate_trickplay),
            },
        )

    async def refresh_library(self) -> None:
        """Start a scan of every library (fallback when paths are unknown)."""
        await self._post("/Library/Refresh")

    async def notify_media_updated(self, updates: Sequence[MediaUpdate]) -> None:
        """Report changed media paths so the server scans only those files."""
        await self._post(
            "/Library/Media/Updated",
            json={
                "Updates": [
                    {"Path": update.path, "UpdateType": update.update_type}
                    for update in updates
                ]
            },
        )

    async def list_virtual_folders(self) -> list[VirtualFolder]:
        response = await self._client.get(
            self.base_url + "/Library/VirtualFolders", headers=self._headers
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            return []
        folders: list[VirtualFolder] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            name = _first(item, "Name", "name")
            item_id = _first(item, "ItemId", "itemId")
            locations = _first(item, "Locations", "locations")
            folders.append(
                VirtualFolder(
                    name=name if isinstance(name, str) and name else None,
                    item_id=item_id if isinstance(item_id, str) and item_id else None,
                    locations=tuple(
                        location
                        for location in locations
                        if isinstance(location, str)
                    )
                    if isinstance(locations, list)
                    else (),
                )
            )
        return folders

    async def ping(self) -> int:
        """Probe ``/System/Info`` and return latency in milliseconds."""
        started = time.perf_counter()
        response = await self._client.get(
            self.base_url + "/System/Info", headers=self._headers
        )
        response.raise_for_status()
        return int((time.perf_counter() - started) * 1000)

    async def _post(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> None:
        response = await self._client.post(
            self.base_url + path,
            headers=self._headers,
            params=params,
            json=json,
        )
        response.raise_for_status()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "EmbyClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _first(payload: dict[str, Any], *names: str) -> Any:
    """Read the first present key; Jellyfin may serialize Pascal/camel case."""
    for name in names:
        if name in payload:
            return payload[name]
    return None
