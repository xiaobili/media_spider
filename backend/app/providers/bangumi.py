"""Bangumi provider for anime subjects and episodes."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any, ClassVar

import httpx

from app import __version__
from app.core.errors import ErrorCode, ProviderError
from app.domain.enums import MediaType, ProviderCacheKind
from app.providers.base import (
    CandidateData,
    EpisodeMeta,
    Metadata,
    ScrapeQuery,
    SeasonMetadata,
)
from app.providers.cache import ProviderCache
from app.providers.limiter import CircuitBreaker, ProviderRateLimiter

API_BASE = "https://api.bgm.tv"
DEFAULT_USER_AGENT = f"MediaSpider/{__version__} (self-hosted media library tool)"
PAGE_LIMIT = 100

_BANGUMI_ANIME_TYPE = 2
_BANGUMI_REAL_TYPE = 6


def _year(value: str | None) -> int | None:
    if not value or len(value) < 4 or not value[:4].isdigit():
        return None
    return int(value[:4])


class BangumiProvider:
    name: ClassVar[str] = "bangumi"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.ANIME,
        MediaType.TV,
        MediaType.MOVIE,
    }

    def __init__(
        self,
        token: str | None = None,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        client: httpx.AsyncClient | None = None,
        cache: ProviderCache | None = None,
        limiter: ProviderRateLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.token = token
        self.user_agent = user_agent
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(timeout=15.0)
        self.cache = cache
        self.limiter = limiter
        self.breaker = breaker
        self._sleep = sleep

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.breaker is not None and not self.breaker.allow():
            raise ProviderError("Bangumi 熔断中", code=ErrorCode.PROVIDER_RATE_LIMITED)

        last_status: int | None = None
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                slot = self.limiter.slot() if self.limiter is not None else nullcontext()
                async with slot:
                    response = await self.client.request(
                        method,
                        f"{API_BASE}{path}",
                        params=params,
                        json=json_body,
                        headers=self._headers(),
                    )
            except httpx.HTTPError as exc:
                last_error = exc
                await self._sleep(2**attempt)
                continue

            last_status = response.status_code
            if response.status_code == 429:
                retry_after = float(response.headers.get("Retry-After", "1"))
                await self._sleep(retry_after)
                continue
            if response.status_code >= 500:
                await self._sleep(2**attempt)
                continue
            if response.status_code >= 400:
                if self.breaker is not None:
                    self.breaker.record_failure()
                code = (
                    ErrorCode.PROVIDER_AUTH_FAILED
                    if response.status_code in (401, 403)
                    else ErrorCode.PROVIDER_UNAVAILABLE
                )
                raise ProviderError(
                    f"Bangumi 返回 {response.status_code}",
                    code=code,
                    detail={"path": path},
                )
            if self.breaker is not None:
                self.breaker.record_success()
            return response.json()

        if self.breaker is not None:
            self.breaker.record_failure()
        if last_status == 429:
            raise ProviderError("Bangumi 限流", code=ErrorCode.PROVIDER_RATE_LIMITED)
        if last_error is not None:
            raise ProviderError(
                "Bangumi 网络错误",
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail={"path": path},
            ) from last_error
        raise ProviderError(
            "Bangumi 暂不可用",
            code=ErrorCode.PROVIDER_UNAVAILABLE,
            detail={"path": path},
        )

    async def _cached(
        self,
        kind: ProviderCacheKind,
        key: dict[str, Any],
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.cache is not None:
            cached = await self.cache.get("bangumi", kind, key)
            if cached is not None:
                return cached
        data = await self._request(method, path, params=params, json_body=json_body)
        if self.cache is not None:
            await self.cache.put("bangumi", kind, key, data)
        return data

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        if not query.titles:
            return []
        types = [2] if query.media_type == MediaType.ANIME else [2, 6]
        body: dict[str, Any] = {"keyword": query.titles[0], "filter": {"type": types}}
        data = await self._cached(
            ProviderCacheKind.SEARCH_ANIME,
            {"keyword": query.titles[0], "types": types},
            "POST",
            "/v0/search/subjects",
            json_body=body,
        )

        candidates: list[CandidateData] = []
        for subject in data.get("data", []):
            images = subject.get("images") or {}
            rating = subject.get("rating") or {}
            subject_type = subject.get("type", _BANGUMI_ANIME_TYPE)
            candidates.append(
                CandidateData(
                    provider="bangumi",
                    provider_id=str(subject["id"]),
                    title=subject.get("name_cn") or subject.get("name") or "",
                    original_title=subject.get("name") or None,
                    year=_year(subject.get("date")),
                    media_type=(
                        MediaType.ANIME
                        if subject_type == _BANGUMI_ANIME_TYPE
                        else MediaType.TV
                    ),
                    overview=subject.get("summary") or None,
                    poster_url=images.get("large") or images.get("common") or None,
                    rating=rating.get("score"),
                    popularity=float(rating["total"]) if rating.get("total") else None,
                )
            )
        return candidates

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        data = await self._cached(
            ProviderCacheKind.DETAIL_ANIME,
            {"subject_id": provider_id},
            "GET",
            f"/v0/subjects/{provider_id}",
        )
        images = data.get("images") or {}
        rating = data.get("rating") or {}
        tags = [tag.get("name") for tag in data.get("tags", []) if tag.get("name")]
        return Metadata(
            provider="bangumi",
            provider_id=str(data["id"]),
            title=data.get("name_cn") or data.get("name") or "",
            original_title=data.get("name") or None,
            year=_year(data.get("date")),
            overview=data.get("summary") or None,
            poster_url=images.get("large") or images.get("common") or None,
            backdrop_url=None,
            genres=tuple(tags[:8]),
            rating=rating.get("score"),
            runtime_minutes=None,
            external_ids={"bangumi": str(data["id"])},
        )

    async def _fetch_episodes_of_type(
        self, provider_id: str, episode_type: int
    ) -> list[EpisodeMeta]:
        episodes: list[EpisodeMeta] = []
        offset = 0
        while True:
            data = await self._cached(
                ProviderCacheKind.EPISODES,
                {
                    "subject_id": provider_id,
                    "type": episode_type,
                    "offset": offset,
                },
                "GET",
                "/v0/episodes",
                params={
                    "subject_id": provider_id,
                    "type": episode_type,
                    "limit": PAGE_LIMIT,
                    "offset": offset,
                },
            )
            items = data.get("data", [])
            for item in items:
                number = item.get("sort") or item.get("ep")
                if number is None:
                    continue
                title = item.get("name_cn") or item.get("name") or None
                episodes.append(
                    EpisodeMeta(
                        episode=int(number),
                        title=title,
                        air_date=item.get("airdate") or None,
                        season=0 if episode_type == 1 else 1,
                        kind="special" if episode_type == 1 else "regular",
                    )
                )
            total = int(data.get("total", 0))
            offset += len(items)
            if not items or offset >= total:
                break
        return episodes

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        episodes = await self._fetch_episodes_of_type(provider_id, 0)
        episodes.extend(await self._fetch_episodes_of_type(provider_id, 1))
        episodes.sort(key=lambda item: (item.season, item.episode))
        return episodes

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        episodes = await self.fetch_episodes(provider_id)
        return SeasonMetadata(
            season=season,
            episodes=tuple(item for item in episodes if item.season == season),
        )
