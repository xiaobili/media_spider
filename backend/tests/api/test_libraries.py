from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient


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
