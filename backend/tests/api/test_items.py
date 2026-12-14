import json
import sqlite3
from typing import Any, ClassVar

import pytest
from app.core.errors import ProviderError
from app.core.ids import new_id
from app.core.time import utc_now_iso
from app.domain.enums import MediaType
from app.providers.base import CandidateData, EpisodeMeta, Metadata, SeasonMetadata
from fastapi.testclient import TestClient

METADATA = {
    "title": "繁花",
    "original_title": "Blossoms",
    "aliases": [],
    "year": 2023,
    "overview": "上海往事",
    "poster_url": None,
    "backdrop_url": None,
    "genres": ["剧情"],
    "runtime_minutes": None,
    "rating": 8.7,
    "provider": "tmdb",
    "provider_id": "1",
    "external_ids": {},
}


def _insert_item(
    db_path,
    library_id: str,
    *,
    kind: str,
    path: str,
    title: str | None = None,
    status: str = "parsed",
    parent_id: str | None = None,
    season: int | None = None,
    episode: int | None = None,
    year: int | None = None,
    metadata: dict[str, Any] | None = None,
    match_provider: str | None = None,
    match_id: str | None = None,
    confidence: int | None = None,
) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
            (
                item_id,
                library_id,
                parent_id,
                kind,
                path,
                title,
                year,
                season,
                episode,
                episode,
                status,
                confidence,
                match_provider,
                match_id,
                json.dumps(metadata or {}),
                now,
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return item_id


def _insert_file(
    db_path,
    item_id: str,
    path: str,
    role: str = "video",
    missing_since: str | None = None,
) -> str:
    file_id = new_id("file_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_files (id, item_id, path, role, size, mtime_ms, hash, "
            "last_seen_at, missing_since, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 100, 1700000000000, NULL, ?, ?, ?, ?)",
            (file_id, item_id, path, role, now, missing_since, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return file_id


def _insert_candidate(db_path, item_id: str, *, selected: bool = True) -> str:
    candidate_id = new_id("cand_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO candidates (id, item_id, provider, provider_id, score, "
            "feature_json, raw_json, selected, created_at) "
            "VALUES (?, ?, 'tmdb', '1', 94, ?, ?, ?, ?)",
            (
                candidate_id,
                item_id,
                json.dumps({"reason": None}),
                json.dumps(
                    {
                        "title": "繁花",
                        "year": 2023,
                        "overview": "上海往事",
                        "poster_url": None,
                    }
                ),
                1 if selected else 0,
                now,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return candidate_id


@pytest.fixture
def items(settings, library: dict[str, str]) -> dict[str, str]:
    library_id = library["library_id"]
    show = _insert_item(
        settings.db_path,
        library_id,
        kind="tv",
        path="/Show",
        title="繁花",
        status="matched",
        year=2023,
        metadata=METADATA,
        match_provider="tmdb",
        match_id="1",
        confidence=94,
    )
    season = _insert_item(
        settings.db_path,
        library_id,
        kind="season",
        path="/Show/Season 01",
        parent_id=show,
        season=1,
        status="parsed",
    )
    e1 = _insert_item(
        settings.db_path,
        library_id,
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=season,
        season=1,
        episode=1,
        status="parsed",
    )
    e2 = _insert_item(
        settings.db_path,
        library_id,
        kind="episode",
        path="/Show/Season 01/e02.mkv",
        parent_id=season,
        season=1,
        episode=2,
        status="parsed",
    )
    _insert_item(
        settings.db_path,
        library_id,
        kind="tv",
        path="/Missing",
        title="旧剧",
        status="missing",
    )
    _insert_file(settings.db_path, e1, "/Show/Season 01/e01.mkv")
    _insert_candidate(settings.db_path, show)
    return {"show": show, "season": season, "e1": e1, "e2": e2}


def test_list_items_defaults_exclude_missing_and_children(
    client: TestClient, library: dict[str, str], items: dict[str, str]
) -> None:
    response = client.get(f"/api/items?library_id={library['library_id']}")

    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == items["show"]
    assert body["items"][0]["display_path"] == "/TV/Show"
    assert body["items"][0]["title"] == "繁花"
    assert body["items"][0]["provider"] == "tmdb"


def test_list_items_include_missing_and_children(
    client: TestClient, library: dict[str, str], items: dict[str, str]
) -> None:
    with_missing = client.get(
        f"/api/items?library_id={library['library_id']}&include_missing=true"
    )
    children = client.get(
        f"/api/items?library_id={library['library_id']}&include_children=true"
    )
    season_children = client.get(
        f"/api/items?library_id={library['library_id']}&parent_id={items['season']}"
    )

    assert with_missing.json()["total"] == 2
    assert children.json()["total"] == 4
    assert season_children.json()["total"] == 2


def test_list_items_filters(
    client: TestClient, library: dict[str, str], items: dict[str, str]
) -> None:
    searched = client.get(f"/api/items?library_id={library['library_id']}&q=繁花")
    matched = client.get(
        f"/api/items?library_id={library['library_id']}&status=matched"
    )

    assert searched.json()["total"] == 1
    assert matched.json()["total"] == 1


def test_summary_includes_metadata_and_tv_counts(
    client: TestClient, library: dict[str, str], items: dict[str, str]
) -> None:
    response = client.get(f"/api/items?library_id={library['library_id']}")

    show = next(
        item for item in response.json()["items"] if item["id"] == items["show"]
    )
    assert show["matched_title"] == "繁花"
    assert show["original_title"] == "Blossoms"
    assert show["genres"] == ["剧情"]
    assert show["rating"] == 8.7
    assert show["season_count"] == 1
    assert show["episode_count"] == 2


def test_search_matches_metadata_title_original_and_alias(
    client: TestClient,
    settings,
    library: dict[str, str],
) -> None:
    movie = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/dune.2024.mkv",
        title="dune.2024",
        year=2024,
        status="matched",
        metadata={
            "title": "沙丘：第二部",
            "original_title": "Dune: Part Two",
            "aliases": ["Dune 2"],
            "year": 2024,
            "overview": None,
            "poster_url": "https://img/poster.jpg",
            "backdrop_url": None,
            "genres": ["科幻"],
            "runtime_minutes": 166,
            "rating": 8.5,
            "provider": "tmdb",
            "provider_id": "693134",
            "external_ids": {},
        },
    )

    for query in ("沙丘", "Dune: Part Two", "Dune 2"):
        response = client.get(
            "/api/items",
            params={"library_id": library["library_id"], "q": query},
        )
        assert response.status_code == 200, response.text
        assert movie in [item["id"] for item in response.json()["items"]]


def test_item_detail_has_metadata_children_files_candidates(
    client: TestClient, items: dict[str, str]
) -> None:
    show = client.get(f"/api/items/{items['show']}")
    episode = client.get(f"/api/items/{items['e1']}")

    assert show.status_code == 200
    show_body = show.json()
    assert show_body["metadata"]["title"] == "繁花"
    assert [child["id"] for child in show_body["children"]] == [items["season"]]
    assert show_body["candidates"][0]["selected"] is True
    assert show_body["candidates"][0]["score"] == 94

    assert episode.status_code == 200
    episode_body = episode.json()
    assert episode_body["display_path"] == "/TV/Show/Season 01/e01.mkv"
    assert len(episode_body["files"]) == 1
    assert episode_body["files"][0]["role"] == "video"


def test_item_detail_excludes_missing_children_files_and_counts(
    client: TestClient,
    settings,
    library: dict[str, str],
    items: dict[str, str],
) -> None:
    _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e99.mkv",
        parent_id=items["season"],
        season=1,
        episode=99,
        status="missing",
    )
    _insert_file(
        settings.db_path,
        items["e1"],
        "/Show/Season 01/e01.mkv.old",
        missing_since=utc_now_iso(),
    )

    season = client.get(f"/api/items/{items['season']}")
    show = client.get(f"/api/items/{items['show']}")
    episode = client.get(f"/api/items/{items['e1']}")

    assert season.status_code == 200
    assert [child["id"] for child in season.json()["children"]] == [
        items["e1"],
        items["e2"],
    ]
    assert show.json()["episode_count"] == 2
    assert len(episode.json()["files"]) == 1
    assert episode.json()["files"][0]["missing_since"] is None


def test_item_detail_reports_tv_counts(
    client: TestClient, items: dict[str, str]
) -> None:
    show = client.get(f"/api/items/{items['show']}")

    assert show.status_code == 200
    assert show.json()["season_count"] == 1
    assert show.json()["episode_count"] == 2


def test_item_detail_counts_flat_tv_episodes(
    client: TestClient, settings, library: dict[str, str]
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Flat Show",
        title="Flat Show",
        status="matched",
    )
    for episode_number in (1, 2):
        _insert_item(
            settings.db_path,
            library["library_id"],
            kind="episode",
            path=f"/Flat Show/e{episode_number:02d}.mkv",
            parent_id=show,
            season=1,
            episode=episode_number,
            status="parsed",
        )

    response = client.get(f"/api/items/{show}")

    assert response.status_code == 200
    assert response.json()["season_count"] == 1
    assert response.json()["episode_count"] == 2


def test_scan_episode_is_rejected(
    client: TestClient, auth_headers: dict[str, str], items: dict[str, str]
) -> None:
    response = client.post(f"/api/items/{items['e1']}/scan", headers=auth_headers)

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


class FakeProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    async def search(self, query: Any) -> list[Any]:
        return []

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        return Metadata(
            provider="tmdb",
            provider_id=provider_id,
            title="繁花",
            original_title="Blossoms",
            year=2023,
            genres=("剧情",),
            rating=8.7,
        )

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        return SeasonMetadata(season=season)

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        return []

    async def aclose(self) -> None:
        return None


class RecordingProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    def __init__(
        self,
        *,
        name: str = "tmdb",
        results: list[CandidateData] | None = None,
        error: str | None = None,
        supported: set[MediaType] | None = None,
    ) -> None:
        self.name = name
        self.results = results or []
        self.error = error
        if supported is not None:
            self.supported_types = supported
        self.queries: list[Any] = []

    async def search(self, query: Any) -> list[CandidateData]:
        self.queries.append(query)
        if self.error is not None:
            raise ProviderError(self.error)
        return list(self.results)


def _candidate(
    *,
    provider: str = "tmdb",
    provider_id: str = "7",
    title: str = "繁花",
) -> CandidateData:
    return CandidateData(
        provider=provider,
        provider_id=provider_id,
        title=title,
        original_title="Blossoms",
        year=2023,
        media_type=MediaType.TV,
        overview="上海往事",
        poster_url=None,
        rating=8.5,
    )


def _patch_providers(
    monkeypatch: pytest.MonkeyPatch, providers: dict[str, Any]
) -> None:
    import app.api.items as items_module

    async def fake_build(db: Any, cipher: Any) -> dict[str, Any]:
        return providers

    async def fake_close(entries: Any) -> None:
        return None

    monkeypatch.setattr(items_module, "build_providers", fake_build)
    monkeypatch.setattr(items_module, "close_providers", fake_close)


def test_search_merges_providers_for_tv_item(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
        year=2023,
        status="needs_review",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    bangumi = RecordingProvider(
        name="bangumi",
        results=[_candidate(provider="bangumi", provider_id="9", title="繁花 动画")],
    )
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": bangumi})

    response = client.get(f"/api/items/{item_id}/search", params={"q": " 繁花 "})

    assert response.status_code == 200
    assert [
        (entry["provider"], entry["provider_id"], entry["title"])
        for entry in response.json()
    ] == [
        ("tmdb", "7", "繁花"),
        ("bangumi", "9", "繁花 动画"),
    ]
    assert tmdb.queries[0].titles == ("繁花",)
    assert tmdb.queries[0].media_type == MediaType.TV
    assert bangumi.queries[0].titles == ("繁花",)


def test_search_uses_movie_media_type_for_movie_items(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/SearchMovie",
        title="繁花",
        year=2023,
    )
    tmdb = RecordingProvider()
    _patch_providers(monkeypatch, {"tmdb": tmdb})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert tmdb.queries[0].media_type == MediaType.MOVIE


def test_search_deduplicates_same_provider_id(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate(), _candidate()])
    _patch_providers(monkeypatch, {"tmdb": tmdb})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert len(response.json()) == 1


def test_search_skips_providers_that_do_not_support_media_type(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    movies_only = RecordingProvider(name="bangumi", supported={MediaType.MOVIE})
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": movies_only})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert [entry["provider"] for entry in response.json()] == ["tmdb"]
    assert movies_only.queries == []


def test_search_returns_results_when_one_provider_fails(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    tmdb = RecordingProvider(results=[_candidate()])
    bangumi = RecordingProvider(name="bangumi", error="Bangumi 限流")
    _patch_providers(monkeypatch, {"tmdb": tmdb, "bangumi": bangumi})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 200
    assert [entry["provider"] for entry in response.json()] == ["tmdb"]


def test_search_reports_error_when_all_providers_fail(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(
        monkeypatch,
        {"tmdb": RecordingProvider(error="TMDB 限流")},
    )

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 502
    assert response.json()["code"] == "PROVIDER_UNAVAILABLE"
    assert "TMDB 限流" in response.json()["message"]


def test_search_rejects_blank_keyword(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(monkeypatch, {"tmdb": RecordingProvider()})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "   "})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_search_rejects_non_top_level_item(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    season_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/SearchShow/Season 01",
        season=1,
    )
    _patch_providers(monkeypatch, {"tmdb": RecordingProvider()})

    response = client.get(f"/api/items/{season_id}/search", params={"q": "繁花"})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_search_requires_a_configured_provider(
    client: TestClient,
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/SearchShow",
        title="繁花",
    )
    _patch_providers(monkeypatch, {})

    response = client.get(f"/api/items/{item_id}/search", params={"q": "繁花"})

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"
    assert response.json()["message"] == "Provider 未配置"


def test_manual_match_updates_item_and_override(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    library: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show2",
        title="繁花",
        year=2023,
        status="needs_review",
    )

    async def fake_build_providers(db: Any, cipher: Any) -> dict[str, Any]:
        return {"tmdb": FakeProvider()}

    async def fake_close(providers: Any) -> None:
        return None

    import app.api.items as items_module

    monkeypatch.setattr(items_module, "build_providers", fake_build_providers)
    monkeypatch.setattr(items_module, "close_providers", fake_close)

    response = client.post(
        f"/api/items/{item_id}/match",
        json={"provider": "tmdb", "provider_id": "9"},
        headers=auth_headers,
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "matched"
    assert body["confidence"] == 100
    assert body["metadata"]["title"] == "繁花"
    assert body["provider_id"] == "9"

    connection = sqlite3.connect(settings.db_path)
    try:
        overrides = connection.execute(
            "SELECT provider, provider_id FROM overrides WHERE library_id = ?",
            (library["library_id"],),
        ).fetchall()
    finally:
        connection.close()
    assert overrides == [("tmdb", "9")]


def test_manual_match_requires_csrf(
    client: TestClient, items: dict[str, str]
) -> None:
    response = client.post(
        f"/api/items/{items['show']}/match",
        json={"provider": "tmdb", "provider_id": "1"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_items_require_session(settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.get("/api/items?library_id=lib_missing")

    assert response.status_code == 401
