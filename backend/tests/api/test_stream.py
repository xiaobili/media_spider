"""API tests for GET /api/stream/{token} (M4 Task 4)."""

from collections.abc import Iterator

import pytest
from app.services import playback_service
from fastapi.testclient import TestClient


@pytest.fixture
def playback_url(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    target = "http://openlist.local/d/Movies/A.mkv?sign=abc"

    async def resolve(_db: object, _endpoint_id: str, _logical_path: str) -> str:
        return target

    monkeypatch.setattr("app.api.stream.resolve_playback_url", resolve)
    yield target


def test_valid_token_redirects_to_playback_url(
    client: TestClient, playback_url: str
) -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv")

    response = client.get(f"/api/stream/{token}", follow_redirects=False)

    assert response.status_code == 302
    assert response.headers["location"] == playback_url
    assert response.headers["cache-control"] == "no-store"


def test_expired_token_returns_410(client: TestClient) -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv", ttl_seconds=-1)

    response = client.get(f"/api/stream/{token}", follow_redirects=False)

    assert response.status_code == 410
    assert response.json()["code"] == "PLAYBACK_TOKEN_EXPIRED"


def test_tampered_token_returns_400(client: TestClient) -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv")
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")

    response = client.get(f"/api/stream/{tampered}", follow_redirects=False)

    assert response.status_code == 400
    assert response.json()["code"] == "PLAYBACK_TOKEN_INVALID"


def test_malformed_token_returns_400(client: TestClient) -> None:
    response = client.get("/api/stream/not-a-token", follow_redirects=False)

    assert response.status_code == 400
    assert response.json()["code"] == "PLAYBACK_TOKEN_INVALID"


def test_unknown_endpoint_returns_404(client: TestClient) -> None:
    token = playback_service.create_token("ep_missing", "/Movies/A.mkv")

    response = client.get(f"/api/stream/{token}", follow_redirects=False)

    assert response.status_code == 404


def test_endpoint_without_playback_support_returns_404(
    client: TestClient,
    auth_headers: dict[str, str],
    media_root: object,
) -> None:
    created = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(media_root)},
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    token = playback_service.create_token(created.json()["id"], "/Movies/A.mkv")

    response = client.get(f"/api/stream/{token}", follow_redirects=False)

    assert response.status_code == 404
