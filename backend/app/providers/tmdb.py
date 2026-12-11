"""TMDB provider (movies and TV, including anime via TV endpoints)."""

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import nullcontext
from typing import Any, ClassVar

import httpx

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

API_BASE = "https://api.themoviedb.org/3"
IMAGE_BASE = "https://image.tmdb.org/t/p"
POSTER_SIZE = "w500"
BACKDROP_SIZE = "w1280"


def _year(value: str | None) -> int | None:
    if not value or len(value) < 4 or not value[:4].isdigit():
        return None
    return int(value[:4])


def _image(path: str | None, size: str) -> str | None:
    if not path:
        return None
    return f"{IMAGE_BASE}/{size}{path}"


class TMDBProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    def __init__(
        self,
        api_key: str | None = None,
        *,
        access_token: str | None = None,
        client: httpx.AsyncClient | None = None,
        cache: ProviderCache | None = None,
        limiter: ProviderRateLimiter | None = None,
        breaker: CircuitBreaker | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key and not access_token:
            raise ProviderError(
                "TMDB 需要 API Key 或 Read Access Token",
                code=ErrorCode.PROVIDER_AUTH_FAILED,
            )
        self.api_key = api_key
        self.access_token = access_token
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
        if self.access_token:
            return {"Authorization": f"Bearer {self.access_token}"}
        return {}

    def _params(self, params: dict[str, Any]) -> dict[str, Any]:
        merged = dict(params)
        if not self.access_token and self.api_key:
            merged["api_key"] = self.api_key
        return merged

    async def _request(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.breaker is not None and not self.breaker.allow():
            raise ProviderError("TMDB 熔断中", code=ErrorCode.PROVIDER_RATE_LIMITED)

        last_status: int | None = None
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                slot = self.limiter.slot() if self.limiter is not None else nullcontext()
                async with slot:
                    response = await self.client.get(
                        f"{API_BASE}{path}",
                        params=self._params(params),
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
                    f"TMDB 返回 {response.status_code}",
                    code=code,
                    detail={"path": path},
                )
            if self.breaker is not None:
                self.breaker.record_success()
            return response.json()

        if self.breaker is not None:
            self.breaker.record_failure()
        if last_status == 429:
            raise ProviderError("TMDB 限流", code=ErrorCode.PROVIDER_RATE_LIMITED)
        if last_error is not None:
            raise ProviderError(
                "TMDB 网络错误",
                code=ErrorCode.PROVIDER_UNAVAILABLE,
                detail={"path": path},
            ) from last_error
        raise ProviderError(
            "TMDB 暂不可用",
            code=ErrorCode.PROVIDER_UNAVAILABLE,
            detail={"path": path},
        )

    async def _cached_get(
        self, kind: ProviderCacheKind, path: str, params: dict[str, Any]
    ) -> dict[str, Any]:
        # The path carries the provider id / season, so it must be part of the
        # cache key; otherwise every detail request shares the same entry.
        cache_key = {"path": path, **params}
        if self.cache is not None:
            cached = await self.cache.get("tmdb", kind, cache_key)
            if cached is not None:
                return cached
        data = await self._request(path, params)
        if self.cache is not None:
            await self.cache.put("tmdb", kind, cache_key, data)
        return data

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        if not query.titles:
            return []
        if query.media_type == MediaType.MOVIE:
            kind = ProviderCacheKind.SEARCH_MOVIE
            path = "/search/movie"
            params: dict[str, Any] = {"query": query.titles[0], "language": "zh-CN"}
            if query.year is not None:
                params["year"] = query.year
        else:
            kind = ProviderCacheKind.SEARCH_TV
            path = "/search/tv"
            params = {"query": query.titles[0], "language": "zh-CN"}
            if query.year is not None:
                params["first_air_date_year"] = query.year

        data = await self._cached_get(kind, path, params)
        candidates: list[CandidateData] = []
        for result in data.get("results", []):
            is_movie = query.media_type == MediaType.MOVIE
            candidates.append(
                CandidateData(
                    provider="tmdb",
                    provider_id=str(result["id"]),
                    title=result.get("title") or result.get("name") or "",
                    original_title=result.get("original_title") or result.get("original_name"),
                    year=_year(
                        result.get("release_date") if is_movie else result.get("first_air_date")
                    ),
                    media_type=MediaType.MOVIE if is_movie else MediaType.TV,
                    overview=result.get("overview") or None,
                    poster_url=_image(result.get("poster_path"), POSTER_SIZE),
                    rating=result.get("vote_average"),
                    popularity=result.get("popularity"),
                )
            )
        return candidates

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        if media_type == MediaType.MOVIE:
            data = await self._detail(ProviderCacheKind.DETAIL_MOVIE, "movie", provider_id, "title")
            return self._movie_metadata(data)
        data = await self._detail(ProviderCacheKind.DETAIL_TV, "tv", provider_id, "name")
        return self._tv_metadata(data)

    async def _detail(
        self,
        kind: ProviderCacheKind,
        path_kind: str,
        provider_id: str,
        title_key: str,
    ) -> dict[str, Any]:
        data = await self._cached_get(
            kind,
            f"/{path_kind}/{provider_id}",
            {"language": "zh-CN", "append_to_response": "external_ids"},
        )
        if data.get(title_key):
            return data
        fallback = await self._cached_get(
            kind,
            f"/{path_kind}/{provider_id}",
            {"language": "en-US", "append_to_response": "external_ids"},
        )
        if fallback.get(title_key):
            return fallback
        return data

    @staticmethod
    def _movie_metadata(data: dict[str, Any]) -> Metadata:
        external: dict[str, str] = {}
        if data.get("imdb_id"):
            external["imdb"] = str(data["imdb_id"])
        for key, value in (data.get("external_ids") or {}).items():
            if key in {"imdb_id", "tvdb_id", "wikidata_id"} and value:
                external[key.replace("_id", "")] = str(value)
        return Metadata(
            provider="tmdb",
            provider_id=str(data["id"]),
            title=data.get("title") or "",
            original_title=data.get("original_title"),
            year=_year(data.get("release_date")),
            overview=data.get("overview") or None,
            poster_url=_image(data.get("poster_path"), POSTER_SIZE),
            backdrop_url=_image(data.get("backdrop_path"), BACKDROP_SIZE),
            genres=tuple(genre["name"] for genre in data.get("genres", [])),
            rating=data.get("vote_average"),
            runtime_minutes=data.get("runtime"),
            external_ids=external,
        )

    @staticmethod
    def _tv_metadata(data: dict[str, Any]) -> Metadata:
        external: dict[str, str] = {}
        for key, value in (data.get("external_ids") or {}).items():
            if key in {"imdb_id", "tvdb_id", "wikidata_id"} and value:
                external[key.replace("_id", "")] = str(value)
        runtimes = data.get("episode_run_time") or []
        seasons = tuple(
            SeasonMetadata(season=int(item["season_number"]))
            for item in data.get("seasons", [])
            if item.get("season_number") is not None
        )
        return Metadata(
            provider="tmdb",
            provider_id=str(data["id"]),
            title=data.get("name") or "",
            original_title=data.get("original_name"),
            year=_year(data.get("first_air_date")),
            overview=data.get("overview") or None,
            poster_url=_image(data.get("poster_path"), POSTER_SIZE),
            backdrop_url=_image(data.get("backdrop_path"), BACKDROP_SIZE),
            genres=tuple(genre["name"] for genre in data.get("genres", [])),
            rating=data.get("vote_average"),
            runtime_minutes=runtimes[0] if runtimes else None,
            external_ids=external,
            seasons=seasons,
        )

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        data = await self._cached_get(
            ProviderCacheKind.SEASON,
            f"/tv/{provider_id}/season/{season}",
            {"language": "zh-CN"},
        )
        episodes = tuple(
            EpisodeMeta(
                episode=int(item["episode_number"]),
                title=item.get("name") or None,
                air_date=item.get("air_date") or None,
            )
            for item in data.get("episodes", [])
            if item.get("episode_number") is not None
        )
        return SeasonMetadata(season=season, episodes=episodes)

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        detail = await self._cached_get(
            ProviderCacheKind.DETAIL_TV,
            f"/tv/{provider_id}",
            {"language": "zh-CN", "append_to_response": "external_ids"},
        )
        episodes: list[EpisodeMeta] = []
        for season in detail.get("seasons", []):
            number = season.get("season_number")
            if number is None:
                continue
            season_data = await self.fetch_season(provider_id, int(number))
            episodes.extend(season_data.episodes)
        episodes.sort(key=lambda item: item.episode)
        return episodes
