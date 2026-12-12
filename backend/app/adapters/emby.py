"""Minimal Emby/Jellyfin client used for post-apply refreshes (M4 Task 5)."""

import time
from urllib.parse import quote

import httpx

DEFAULT_TIMEOUT_SECONDS = 5.0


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

    async def refresh_item(self, item_id: str) -> None:
        await self._post(f"/Items/{quote(item_id, safe='')}/Refresh")

    async def refresh_library(self) -> None:
        await self._post("/Library/Refresh")

    async def ping(self) -> int:
        """Probe ``/System/Info`` and return latency in milliseconds."""
        started = time.perf_counter()
        response = await self._client.get(
            self.base_url + "/System/Info", headers=self._headers
        )
        response.raise_for_status()
        return int((time.perf_counter() - started) * 1000)

    async def _post(self, path: str) -> None:
        response = await self._client.post(self.base_url + path, headers=self._headers)
        response.raise_for_status()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "EmbyClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()
