import sqlite3
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.api.test_items import _insert_file, _insert_item


@pytest.fixture
def endpoint_id(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> str:
    response = client.post(
        "/api/endpoints",
        json={
            "name": "本地媒体",
            "kind": "local",
            "base_url": str(media_root),
            "root_path": "/",
        },
        headers=auth_headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _create_library(
    client: TestClient, headers: dict[str, str], endpoint_id: str, **overrides: Any
) -> dict[str, Any]:
    payload = {
        "name": "电视剧库",
        "endpoint_id": endpoint_id,
        "root_path": "/TV",
        "media_type": "tv",
        "provider_priority": ["tmdb", "bangumi"],
        **overrides,
    }
    response = client.post("/api/libraries", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_library_crud_and_defaults(
    client: TestClient,
    auth_headers: dict[str, str],
    endpoint_id: str,
    media_root: Path,
) -> None:
    created = _create_library(client, auth_headers, endpoint_id)

    assert created["id"].startswith("lib_")
    assert created["root_path"] == "/TV"
    assert created["provider_priority"] == ["tmdb", "bangumi"]
    assert created["scan_options"]["min_size_mb"] == 50
    assert created["scan_options"]["hash_mode"] == "off"
    assert created["strm_options"]["url_strategy"] == "resolver"
    assert created["stats"] == {
        "item_count": 0,
        "review_count": 0,
        "missing_count": 0,
        "last_run_at": None,
        "last_run_status": None,
    }

    listing = client.get("/api/libraries")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1

    updated = client.patch(
        f"/api/libraries/{created['id']}",
        json={"auto_threshold": 80, "review_threshold": 70, "write_concurrency": 8},
        headers=auth_headers,
    )
    assert updated.status_code == 200
    assert updated.json()["auto_threshold"] == 80
    assert updated.json()["write_concurrency"] == 8

    detail = client.get(f"/api/libraries/{created['id']}")
    assert detail.status_code == 200
    assert detail.json()["name"] == "电视剧库"

    deleted = client.delete(f"/api/libraries/{created['id']}", headers=auth_headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/libraries/{created['id']}").status_code == 404


def test_library_rejects_invalid_thresholds(
    client: TestClient, auth_headers: dict[str, str], endpoint_id: str
) -> None:
    response = client.post(
        "/api/libraries",
        json={
            "name": "坏配置",
            "endpoint_id": endpoint_id,
            "root_path": "/TV",
            "media_type": "tv",
            "auto_threshold": 50,
            "review_threshold": 70,
        },
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_library_patch_rejects_invalid_threshold_combination(
    client: TestClient, auth_headers: dict[str, str], endpoint_id: str
) -> None:
    library = _create_library(client, auth_headers, endpoint_id)

    response = client.patch(
        f"/api/libraries/{library['id']}",
        json={"auto_threshold": 10},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_library_requires_existing_endpoint(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/libraries",
        json={
            "name": "孤立库",
            "endpoint_id": "ep_missing",
            "root_path": "/TV",
            "media_type": "tv",
        },
        headers=auth_headers,
    )

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def test_library_test_endpoint_path(
    client: TestClient,
    auth_headers: dict[str, str],
    endpoint_id: str,
    media_root: Path,
) -> None:
    (media_root / "TV").mkdir()
    library = _create_library(client, auth_headers, endpoint_id)

    response = client.post(f"/api/libraries/{library['id']}/test", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["message"] is None


def test_library_test_reports_missing_path(
    client: TestClient, auth_headers: dict[str, str], endpoint_id: str
) -> None:
    library = _create_library(client, auth_headers, endpoint_id)

    response = client.post(f"/api/libraries/{library['id']}/test", headers=auth_headers)

    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["message"] == "路径不存在或不是目录"


def test_endpoint_in_use_cannot_be_deleted(
    client: TestClient, auth_headers: dict[str, str], endpoint_id: str
) -> None:
    library = _create_library(client, auth_headers, endpoint_id)

    blocked = client.delete(f"/api/endpoints/{endpoint_id}", headers=auth_headers)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "CONFLICT"

    client.delete(f"/api/libraries/{library['id']}", headers=auth_headers)
    allowed = client.delete(f"/api/endpoints/{endpoint_id}", headers=auth_headers)
    assert allowed.status_code == 204


def test_clear_library_cache_deletes_only_target_library(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    other = _create_library(
        client,
        auth_headers,
        library["endpoint_id"],
        name="电影库",
        root_path="/Movies",
        media_type="movie",
    )
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="繁花",
        year=2023,
        status="matched",
        match_provider="tmdb",
        match_id="1",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/e01.mkv",
        parent_id=show,
        season=1,
        episode=1,
        status="matched",
    )
    other_item = _insert_item(
        settings.db_path,
        other["id"],
        kind="movie",
        path="/Movies/other.mkv",
        title="其他电影",
        status="matched",
    )
    _insert_file(settings.db_path, episode, "/Show/e01.mkv")
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.executemany(
            "INSERT INTO overrides (id, library_id, fingerprint, provider, provider_id, "
            "payload_json, created_at, updated_at) VALUES (?, ?, ?, 'tmdb', '1', '{}', "
            "'2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
            [
                ("ovr_lib", library["library_id"], "fp_lib"),
                ("ovr_other", other["id"], "fp_other"),
            ],
        )
        connection.execute(
            "INSERT INTO provider_cache (id, provider, cache_kind, query_hash, "
            "payload_json, fetched_at, expires_at) VALUES ('pc_test', 'tmdb', "
            "'search_tv', 'h', '{}', '2026-12-10T00:00:00.000Z', "
            "'2099-01-01T00:00:00.000Z')"
        )
        connection.commit()
    finally:
        connection.close()

    response = client.delete(
        f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 2, "deleted_overrides": 1}
    assert client.get(f"/api/libraries/{library['library_id']}").status_code == 200
    connection = sqlite3.connect(settings.db_path)
    try:
        assert connection.execute(
            "SELECT id FROM media_items ORDER BY id"
        ).fetchall() == [(other_item,)]
        assert connection.execute("SELECT id FROM media_files").fetchall() == []
        assert connection.execute(
            "SELECT id FROM overrides ORDER BY id"
        ).fetchall() == [("ovr_other",)]
        assert connection.execute(
            "SELECT COUNT(*) FROM provider_cache"
        ).fetchone() == (1,)
    finally:
        connection.close()


def test_clear_library_cache_rejects_busy_and_validates_request(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="matched",
    )
    no_csrf = client.delete(f"/api/libraries/{library['library_id']}/cache")
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"
    guard = sqlite3.connect(settings.db_path)
    try:
        assert guard.execute(
            "SELECT COUNT(*) FROM media_items WHERE id = ?", (item_id,)
        ).fetchone() == (1,)
    finally:
        guard.close()

    missing = client.delete("/api/libraries/lib_missing/cache", headers=auth_headers)
    assert missing.status_code == 404

    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stats_json, "
            "created_at) VALUES ('run_test', ?, 'identify', 'incremental', 'running', "
            "'{}', '2026-12-10T00:00:00.000Z')",
            (library["library_id"],),
        )
        connection.commit()
        blocked_run = client.delete(
            f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
        )
        assert blocked_run.status_code == 409
        assert blocked_run.json()["code"] == "LIBRARY_BUSY"

        connection.execute("UPDATE runs SET status = 'completed'")
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_test', ?, 'applying', 'review_all', '{}', "
            "'2026-12-10T00:00:00.000Z')",
            (library["library_id"],),
        )
        connection.commit()
        blocked_apply = client.delete(
            f"/api/libraries/{library['library_id']}/cache", headers=auth_headers
        )
        assert blocked_apply.status_code == 409
        assert blocked_apply.json()["code"] == "LIBRARY_BUSY"
        assert connection.execute(
            "SELECT COUNT(*) FROM media_items WHERE id = ?", (item_id,)
        ).fetchone() == (1,)
    finally:
        connection.close()
