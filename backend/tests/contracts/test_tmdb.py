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
async def test_tv_metadata_includes_emby_fields_and_credits() -> None:
    respx.get(f"{API_BASE}/tv/2").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 2,
                "name": "绝命毒师",
                "original_name": "Breaking Bad",
                "original_language": "en",
                "first_air_date": "2008-01-20",
                "last_air_date": "2013-09-29",
                "status": "Ended",
                "overview": "overview",
                "genres": [{"name": "剧情"}],
                "networks": [{"name": "AMC"}],
                "keywords": {"results": [{"name": "drugs"}]},
                "content_ratings": {
                    "results": [{"iso_3166_1": "US", "rating": "TV-MA"}]
                },
                "credits": {
                    "cast": [
                        {
                            "name": "布莱恩·克兰斯顿",
                            "character": "Walter White",
                            "order": 0,
                            "profile_path": "/bryan.jpg",
                        }
                    ],
                    "crew": [
                        {
                            "name": "文斯·吉利根",
                            "job": "Creator",
                            "department": "Writing",
                            "profile_path": None,
                        }
                    ],
                },
                "images": {
                    "logos": [{"file_path": "/logo.png", "iso_639_1": "en"}],
                    "backdrops": [{"file_path": "/land.jpg"}],
                },
                "seasons": [
                    {
                        "season_number": 1,
                        "name": "第 1 季",
                        "overview": "季简介",
                        "air_date": "2008-01-19",
                        "poster_path": "/season.jpg",
                        "id": 3572,
                    }
                ],
                "external_ids": {
                    "imdb_id": "tt0903747",
                    "tvdb_id": 81189,
                    "tvrage_id": 18164,
                },
            },
        )
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        metadata = await provider.fetch("2", MediaType.TV)
    finally:
        await client.aclose()

    assert metadata.original_language == "en"
    assert metadata.content_rating == "TV-MA"
    assert metadata.status == "Ended"
    assert metadata.first_air_date == "2008-01-20"
    assert metadata.last_air_date == "2013-09-29"
    assert metadata.networks == ("AMC",)
    assert metadata.keywords == ("drugs",)
    assert metadata.logo_url == "https://image.tmdb.org/t/p/w500/logo.png"
    assert metadata.landscape_url == "https://image.tmdb.org/t/p/w1280/land.jpg"
    assert [credit.name for credit in metadata.credits] == [
        "布莱恩·克兰斯顿",
        "文斯·吉利根",
    ]
    assert metadata.credits[0].kind == "Actor"
    assert metadata.credits[0].role == "Walter White"
    assert metadata.credits[0].thumb_url == "https://image.tmdb.org/t/p/w185/bryan.jpg"
    assert metadata.credits[1].kind == "Creator"
    assert metadata.credits[1].thumb_url is None
    season = metadata.seasons[0]
    assert season.title == "第 1 季"
    assert season.overview == "季简介"
    assert season.air_date == "2008-01-19"
    assert season.poster_url == "https://image.tmdb.org/t/p/w500/season.jpg"
    assert season.tmdb_id == "3572"


@respx.mock
async def test_season_episodes_include_credits_and_still() -> None:
    respx.get(f"{API_BASE}/tv/2/season/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "season_number": 1,
                "name": "第 1 季",
                "overview": "季简介",
                "air_date": "2008-01-19",
                "poster_path": "/season.jpg",
                "id": 3572,
                "episodes": [
                    {
                        "id": 62085,
                        "episode_number": 1,
                        "name": "向导",
                        "overview": "集简介",
                        "air_date": "2008-01-19",
                        "still_path": "/still.jpg",
                        "vote_average": 8.51,
                        "crew": [
                            {
                                "name": "文斯·吉利根",
                                "job": "Director",
                                "department": "Directing",
                                "profile_path": "/vince.jpg",
                            },
                            {
                                "name": "文斯·吉利根",
                                "job": "Writer",
                                "department": "Writing",
                                "profile_path": "/vince.jpg",
                            },
                        ],
                        "guest_stars": [
                            {
                                "name": "Aaron Hill",
                                "character": "Jock",
                                "order": 500,
                                "profile_path": None,
                            }
                        ],
                    }
                ],
            },
        )
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        season = await provider.fetch_season("2", 1)
    finally:
        await client.aclose()

    assert season.title == "第 1 季"
    assert season.overview == "季简介"
    assert season.poster_url == "https://image.tmdb.org/t/p/w500/season.jpg"
    assert season.tmdb_id == "3572"
    episode = season.episodes[0]
    assert episode.overview == "集简介"
    assert episode.rating == 8.51
    assert episode.still_url == "https://image.tmdb.org/t/p/w300/still.jpg"
    assert episode.external_ids == {"tmdb": "62085"}
    assert [(credit.name, credit.kind) for credit in episode.credits] == [
        ("文斯·吉利根", "Director"),
        ("文斯·吉利根", "Writer"),
        ("Aaron Hill", "GuestStar"),
    ]
    assert episode.credits[0].thumb_url == "https://image.tmdb.org/t/p/w185/vince.jpg"


@respx.mock
async def test_movie_metadata_includes_rating_and_credits() -> None:
    respx.get(f"{API_BASE}/movie/1").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 1,
                "title": "泥面人",
                "original_title": "The Clay Man",
                "original_language": "zh",
                "release_date": "2026-01-02",
                "status": "Released",
                "runtime": 118,
                "genres": [{"name": "剧情"}],
                "production_companies": [{"name": "Studio A"}],
                "keywords": {"keywords": [{"name": "clay"}]},
                "release_dates": {
                    "results": [
                        {
                            "iso_3166_1": "US",
                            "release_dates": [{"certification": "R"}],
                        }
                    ]
                },
                "credits": {
                    "cast": [
                        {
                            "name": "主演",
                            "character": "Hero",
                            "order": 0,
                            "profile_path": "/hero.jpg",
                        }
                    ],
                    "crew": [
                        {"name": "导演", "job": "Director", "department": "Directing"}
                    ],
                },
                "external_ids": {"imdb_id": "tt0000042"},
            },
        )
    )
    client = httpx.AsyncClient()
    provider = TMDBProvider(api_key="key", client=client)
    try:
        metadata = await provider.fetch("1", MediaType.MOVIE)
    finally:
        await client.aclose()

    assert metadata.content_rating == "R"
    assert metadata.status == "Released"
    assert metadata.original_language == "zh"
    assert metadata.studios == ("Studio A",)
    assert metadata.keywords == ("clay",)
    assert metadata.credits[0].kind == "Actor"
    assert metadata.credits[1].kind == "Director"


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
