from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, secret_key="test-secret", log_level="ERROR")


@pytest.fixture
def app(settings: Settings) -> Any:
    return create_app(settings)


@pytest.fixture
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        response = test_client.post(
            "/api/auth/setup", json={"username": "admin", "password": "pw"}
        )
        assert response.status_code == 201, response.text
        yield test_client


@pytest.fixture
def csrf_token(client: TestClient) -> str:
    response = client.get("/api/auth/me")
    assert response.status_code == 200
    return str(response.json()["csrf_token"])


@pytest.fixture
def auth_headers(csrf_token: str) -> dict[str, str]:
    return {"X-CSRF-Token": csrf_token}


@pytest.fixture
def media_root(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    root.mkdir()
    return root


@pytest.fixture
def library(client: TestClient, auth_headers: dict[str, str], media_root: Path) -> dict[str, str]:
    endpoint = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(media_root)},
        headers=auth_headers,
    )
    assert endpoint.status_code == 201, endpoint.text
    created = client.post(
        "/api/libraries",
        json={
            "name": "TV",
            "endpoint_id": endpoint.json()["id"],
            "root_path": "/TV",
            "media_type": "tv",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    return {
        "endpoint_id": str(endpoint.json()["id"]),
        "library_id": str(created.json()["id"]),
    }
