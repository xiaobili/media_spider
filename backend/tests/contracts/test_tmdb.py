from pathlib import Path

import httpx
import pytest
import respx
from app.core.errors import ErrorCode, ProviderError
from app.db.session import Database
from app.domain.enums import MediaType
from app.providers.base import ScrapeQuery
from app.providers.cache import ProviderCache
from app.providers.tmdb import API_BASE, TMDBProvider

SEARCH_MOVIE = {
    "results": [
        {
            "id": 1,
            "title": "繁花",
            "original_title": "Blossoms",
            "release_date": "2023-12-27",
            "overview": "上海往事",
            "poster_path": "/poster.jpg",
            "vote_average": 8.5,
            "popularity": 12.0,
        }
    ]
}
SEARCH_TV = {
    "results": [
        {
            "id": 2,
            "name": "繁花",
            "original_name": "Blossoms",
            "first_air_date": "2023-12-27",
            "overview": "上海往事",
            "poster_path": "/tv.jpg",
            "vote_average": 9.0,
            "popularity": 20.0,
        }
    ]
}


async def _noop(_: float) -> None:
    return None


@respx.mock
async def test_search_movie_maps_candidates() -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        return_value=httpx.Response(200, json=SEARCH_MOVIE)
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        results = await provider.search(
            ScrapeQuery(titles=("繁花",), year=2023, media_type=MediaType.MOVIE)
        )
    finally:
        await client.aclose()

    assert len(results) == 1
    candidate = results[0]
    assert candidate.provider == "tmdb"
    assert candidate.provider_id == "1"
    assert candidate.title == "繁花"
    assert candidate.original_title == "Blossoms"
    assert candidate.year == 2023
    assert candidate.media_type == MediaType.MOVIE
    assert candidate.poster_url == "https://image.tmdb.org/t/p/w500/poster.jpg"
    request = route.calls[0].request
    assert request.url.params["api_key"] == "key"
    assert request.url.params["query"] == "繁花"
    assert request.url.params["year"] == "2023"


@respx.mock
async def test_search_tv_maps_candidates() -> None:
    route = respx.get(f"{API_BASE}/search/tv").mock(
        return_value=httpx.Response(200, json=SEARCH_TV)
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        results = await provider.search(
            ScrapeQuery(titles=("繁花",), year=2023, media_type=MediaType.TV)
        )
    finally:
        await client.aclose()

    assert results[0].media_type == MediaType.TV
    assert results[0].year == 2023
    assert route.calls[0].request.url.params["first_air_date_year"] == "2023"


@respx.mock
async def test_access_token_uses_bearer_header() -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        return_value=httpx.Response(200, json=SEARCH_MOVIE)
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(access_token="token-value", client=client)
    try:
        await provider.search(
            ScrapeQuery(titles=("繁花",), year=None, media_type=MediaType.MOVIE)
        )
    finally:
        await client.aclose()

    request = route.calls[0].request
    assert request.headers["authorization"] == "Bearer token-value"
    assert "api_key" not in request.url.params


@respx.mock
async def test_detail_falls_back_to_english() -> None:
    route = respx.get(f"{API_BASE}/movie/1").mock(
        side_effect=[
            httpx.Response(
                200,
                json={
                    "id": 1,
                    "title": "",
                    "original_title": "Orig",
                    "release_date": "2023-01-01",
                },
            ),
            httpx.Response(
                200,
                json={
                    "id": 1,
                    "title": "Fallback",
                    "original_title": "Orig",
                    "release_date": "2023-01-01",
                },
            ),
        ]
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        metadata = await provider.fetch("1", MediaType.MOVIE)
    finally:
        await client.aclose()

    assert metadata.title == "Fallback"
    assert metadata.year == 2023
    assert route.calls[0].request.url.params["language"] == "zh-CN"
    assert route.calls[1].request.url.params["language"] == "en-US"


@respx.mock
async def test_tv_metadata_and_episodes() -> None:
    respx.get(f"{API_BASE}/tv/2").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 2,
                "name": "Show",
                "original_name": "Show",
                "first_air_date": "2020-01-01",
                "overview": "overview",
                "genres": [{"name": "剧情"}],
                "episode_run_time": [45],
                "seasons": [{"season_number": 1}, {"season_number": 2}],
                "external_ids": {"imdb_id": "tt1", "tvdb_id": 99},
            },
        )
    )
    respx.get(f"{API_BASE}/tv/2/season/1").mock(
        return_value=httpx.Response(
            200,
            json={"episodes": [{"episode_number": 1, "name": "第一集", "air_date": "2020-01-01"}]},
        )
    )
    respx.get(f"{API_BASE}/tv/2/season/2").mock(
        return_value=httpx.Response(
            200,
            json={"episodes": [{"episode_number": 1, "name": "第二季第一集"}]},
        )
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        metadata = await provider.fetch("2", MediaType.TV)
        episodes = await provider.fetch_episodes("2")
    finally:
        await client.aclose()

    assert metadata.title == "Show"
    assert metadata.genres == ("剧情",)
    assert metadata.runtime_minutes == 45
    assert metadata.external_ids["imdb"] == "tt1"
    assert [season.season for season in metadata.seasons] == [1, 2]
    assert [episode.title for episode in episodes] == ["第一集", "第二季第一集"]


@respx.mock
async def test_auth_error_is_not_retried() -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        return_value=httpx.Response(401, json={"status_message": "invalid key"})
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="bad", client=client, sleep=_noop)
    try:
        with pytest.raises(ProviderError) as error:
            await provider.search(
                ScrapeQuery(titles=("x",), year=None, media_type=MediaType.MOVIE)
            )
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.PROVIDER_AUTH_FAILED
    assert len(route.calls) == 1


@respx.mock
async def test_server_error_is_retried() -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        side_effect=[
            httpx.Response(500, json={}),
            httpx.Response(200, json=SEARCH_MOVIE),
        ]
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client, sleep=_noop)
    try:
        results = await provider.search(
            ScrapeQuery(titles=("繁花",), year=None, media_type=MediaType.MOVIE)
        )
    finally:
        await client.aclose()

    assert len(results) == 1
    assert len(route.calls) == 2


@respx.mock
async def test_rate_limit_retries_after_retry_after() -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "0"}),
            httpx.Response(200, json=SEARCH_MOVIE),
        ]
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client, sleep=_noop)
    try:
        results = await provider.search(
            ScrapeQuery(titles=("繁花",), year=None, media_type=MediaType.MOVIE)
        )
    finally:
        await client.aclose()

    assert len(results) == 1
    assert len(route.calls) == 2


@respx.mock
async def test_cache_avoids_second_request(tmp_path: Path) -> None:
    route = respx.get(f"{API_BASE}/search/movie").mock(
        return_value=httpx.Response(200, json=SEARCH_MOVIE)
    )
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'cache.db'}")
    await database.create_all()
    client = httpx.AsyncClient()
    try:
        async with database.session_factory() as db:
            provider = TMDBProvider(
                api_key="key", client=client, cache=ProviderCache(db)
            )
            query = ScrapeQuery(titles=("繁花",), year=None, media_type=MediaType.MOVIE)
            first = await provider.search(query)
            second = await provider.search(query)
            await db.commit()
    finally:
        await client.aclose()
        await database.dispose()

    assert len(first) == 1 and len(second) == 1
    assert len(route.calls) == 1


@respx.mock
async def test_detail_cache_is_scoped_by_provider_id(tmp_path: Path) -> None:
    first_route = respx.get(f"{API_BASE}/tv/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 1,
                "name": "Show One",
                "first_air_date": "2024-01-01",
                "overview": "one",
                "external_ids": {},
            },
        )
    )
    second_route = respx.get(f"{API_BASE}/tv/2").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 2,
                "name": "Show Two",
                "first_air_date": "2024-01-01",
                "overview": "two",
                "external_ids": {},
            },
        )
    )
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'detail-cache.db'}")
    await database.create_all()
    client = httpx.AsyncClient()
    try:
        async with database.session_factory() as db:
            provider = TMDBProvider(
                api_key="key", client=client, cache=ProviderCache(db)
            )
            first = await provider.fetch("1", MediaType.TV)
            second = await provider.fetch("2", MediaType.TV)
            await db.commit()
    finally:
        await client.aclose()
        await database.dispose()

    assert first.title == "Show One"
    assert second.title == "Show Two"
    assert first_route.called
    assert second_route.called


def test_provider_requires_credentials() -> None:
    with pytest.raises(ProviderError):
        TMDBProvider()
