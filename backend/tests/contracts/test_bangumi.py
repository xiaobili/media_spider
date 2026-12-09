import json

import httpx
import pytest
import respx
from app.core.errors import ErrorCode, ProviderError
from app.domain.enums import MediaType
from app.providers.bangumi import API_BASE, DEFAULT_USER_AGENT, BangumiProvider
from app.providers.base import ScrapeQuery

SEARCH_RESULT = {
    "data": [
        {
            "id": 2,
            "type": 2,
            "name": "Sousou no Frieren",
            "name_cn": "葬送的芙莉莲",
            "date": "2023-09-29",
            "summary": "勇者一行",
            "images": {"large": "https://lain.bgm.tv/pic/cover/l/x.jpg"},
            "rating": {"score": 9.2, "total": 1000},
        }
    ]
}


async def _noop(_: float) -> None:
    return None


@respx.mock
async def test_search_maps_candidates_and_headers() -> None:
    route = respx.post(f"{API_BASE}/v0/search/subjects").mock(
        return_value=httpx.Response(200, json=SEARCH_RESULT)
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client)
    try:
        results = await provider.search(
            ScrapeQuery(titles=("葬送的芙莉莲",), year=None, media_type=MediaType.ANIME)
        )
    finally:
        await client.aclose()

    assert len(results) == 1
    candidate = results[0]
    assert candidate.title == "葬送的芙莉莲"
    assert candidate.original_title == "Sousou no Frieren"
    assert candidate.year == 2023
    assert candidate.media_type == MediaType.ANIME
    assert candidate.provider == "bangumi"
    request = route.calls[0].request
    assert request.headers["user-agent"] == DEFAULT_USER_AGENT
    body = json.loads(request.content)
    assert body["keyword"] == "葬送的芙莉莲"
    assert body["filter"]["type"] == [2]


@respx.mock
async def test_token_uses_bearer_header() -> None:
    route = respx.post(f"{API_BASE}/v0/search/subjects").mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(token="bgm-token", client=client)
    try:
        await provider.search(
            ScrapeQuery(titles=("x",), year=None, media_type=MediaType.ANIME)
        )
    finally:
        await client.aclose()

    assert route.calls[0].request.headers["authorization"] == "Bearer bgm-token"


@respx.mock
async def test_subject_detail_maps_metadata() -> None:
    respx.get(f"{API_BASE}/v0/subjects/2").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": 2,
                "name": "Sousou no Frieren",
                "name_cn": "葬送的芙莉莲",
                "date": "2023-09-29",
                "summary": "勇者一行",
                "images": {"large": "https://lain.bgm.tv/pic/cover/l/x.jpg"},
                "rating": {"score": 9.2},
                "tags": [{"name": "奇幻"}, {"name": "冒险"}],
            },
        )
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client)
    try:
        metadata = await provider.fetch("2", MediaType.ANIME)
    finally:
        await client.aclose()

    assert metadata.title == "葬送的芙莉莲"
    assert metadata.original_title == "Sousou no Frieren"
    assert metadata.year == 2023
    assert metadata.genres == ("奇幻", "冒险")
    assert metadata.rating == 9.2
    assert metadata.external_ids == {"bangumi": "2"}


@respx.mock
async def test_episodes_map_specials_to_season_zero() -> None:
    def episodes_handler(request: httpx.Request) -> httpx.Response:
        if request.url.params["type"] == "0":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"sort": 1, "name": "第一集", "airdate": "2023-09-29"},
                        {"sort": 2, "name": "第二集"},
                    ],
                    "total": 2,
                },
            )
        return httpx.Response(
            200, json={"data": [{"sort": 1, "name": "SP1"}], "total": 1}
        )

    route = respx.get(f"{API_BASE}/v0/episodes").mock(side_effect=episodes_handler)
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client)
    try:
        episodes = await provider.fetch_episodes("2")
        season_one = await provider.fetch_season("2", 1)
    finally:
        await client.aclose()

    assert [episode.episode for episode in episodes] == [1, 1, 2]
    special = episodes[0]
    assert special.season == 0 and special.kind == "special"
    assert [episode.episode for episode in season_one.episodes] == [1, 2]
    assert route.calls[0].request.url.params["type"] == "0"
    assert route.calls[1].request.url.params["type"] == "1"


@respx.mock
async def test_episode_pagination() -> None:
    first_page = [{"sort": index + 1, "name": f"E{index + 1}"} for index in range(100)]
    route = respx.get(f"{API_BASE}/v0/episodes").mock(
        side_effect=[
            httpx.Response(200, json={"data": first_page, "total": 101}),
            httpx.Response(200, json={"data": [{"sort": 101}], "total": 101}),
            httpx.Response(200, json={"data": [], "total": 0}),
        ]
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client)
    try:
        episodes = await provider.fetch_episodes("2")
    finally:
        await client.aclose()

    assert len(episodes) == 101
    assert route.calls[1].request.url.params["offset"] == "100"


@respx.mock
async def test_auth_error_is_not_retried() -> None:
    route = respx.get(f"{API_BASE}/v0/subjects/2").mock(
        return_value=httpx.Response(401, json={"title": "unauthorized"})
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client, sleep=_noop)
    try:
        with pytest.raises(ProviderError) as error:
            await provider.fetch("2", MediaType.ANIME)
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.PROVIDER_AUTH_FAILED
    assert len(route.calls) == 1


@respx.mock
async def test_server_error_is_retried() -> None:
    route = respx.get(f"{API_BASE}/v0/subjects/2").mock(
        side_effect=[
            httpx.Response(503, json={}),
            httpx.Response(
                200,
                json={
                    "id": 2,
                    "name": "Show",
                    "name_cn": "剧",
                    "date": "2023-01-01",
                },
            ),
        ]
    )
    client = httpx.AsyncClient()
    provider = BangumiProvider(client=client, sleep=_noop)
    try:
        metadata = await provider.fetch("2", MediaType.ANIME)
    finally:
        await client.aclose()

    assert metadata.title == "剧"
    assert len(route.calls) == 2
