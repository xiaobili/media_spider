import json
import sqlite3
from pathlib import Path
from typing import Any

import httpx
import respx
from app.core.config import Settings
from app.core.crypto import SecretCipher
from fastapi.testclient import TestClient


def _create_endpoint(
    client: TestClient,
    headers: dict[str, str],
    media_root: Path,
    **overrides: Any,
) -> dict[str, Any]:
    payload = {
        "name": "本地媒体",
        "kind": "local",
        "base_url": str(media_root),
        "root_path": "/",
        **overrides,
    }
    response = client.post("/api/endpoints", json=payload, headers=headers)
    assert response.status_code == 201, response.text
    return response.json()


def test_endpoint_crud_and_capabilities(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    created = _create_endpoint(client, auth_headers, media_root)

    assert created["id"].startswith("ep_")
    assert created["credentials_configured"] is False
    assert created["capabilities"]["driver"] == "local"
    assert created["capabilities_checked_at"] is not None

    listing = client.get("/api/endpoints")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1

    updated = client.patch(
        f"/api/endpoints/{created['id']}",
        json={"name": "改名后的端点", "root_path": "/media"},
        headers=auth_headers,
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "改名后的端点"
    assert updated.json()["root_path"] == "/media"

    tested = client.post(
        f"/api/endpoints/{created['id']}/test", headers=auth_headers
    )
    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert tested.json()["capabilities"]["list"] is True

    refreshed = client.post(
        f"/api/endpoints/{created['id']}/refresh-capabilities", headers=auth_headers
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["hash"] is True

    deleted = client.delete(f"/api/endpoints/{created['id']}", headers=auth_headers)
    assert deleted.status_code == 204
    assert client.get(f"/api/endpoints/{created['id']}").status_code == 404


def test_credentials_are_encrypted(
    client: TestClient,
    auth_headers: dict[str, str],
    media_root: Path,
    settings: Settings,
) -> None:
    created = _create_endpoint(
        client,
        auth_headers,
        media_root,
        credentials={"token": "super-secret-token"},
    )

    assert created["credentials_configured"] is True
    assert "super-secret-token" not in json.dumps(created)

    connection = sqlite3.connect(settings.db_path)
    try:
        stored = connection.execute(
            "SELECT credentials_enc FROM endpoints WHERE id = ?", (created["id"],)
        ).fetchone()
    finally:
        connection.close()

    assert stored is not None
    ciphertext = stored[0]
    assert "super-secret-token" not in ciphertext
    cipher = SecretCipher("test-secret")
    assert json.loads(cipher.decrypt(ciphertext))["token"] == "super-secret-token"


def test_openlist_endpoint_requires_http_base_url(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/endpoints",
        json={"name": "网盘", "kind": "openlist"},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_openlist_endpoint_without_credentials_reports_auth_failure(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/endpoints",
        json={
            "name": "网盘",
            "kind": "openlist",
            "base_url": "http://127.0.0.1:5244",
        },
        headers=auth_headers,
    )

    assert response.status_code == 201
    assert response.json()["capabilities"] is None

    tested = client.post(
        f"/api/endpoints/{response.json()['id']}/test", headers=auth_headers
    )
    assert tested.status_code == 200
    assert tested.json()["ok"] is False
    assert "凭据" in tested.json()["message"]


def test_endpoint_write_requires_csrf(
    client: TestClient, media_root: Path
) -> None:
    response = client.post(
        "/api/endpoints",
        json={"name": "x", "kind": "local", "base_url": str(media_root)},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_endpoint_requires_session(settings: Settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.get("/api/endpoints")

    assert response.status_code == 401


@respx.mock
def test_openlist_endpoint_probe_with_token(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    route = respx.post("http://openlist.local/api/fs/list").mock(
        return_value=httpx.Response(
            200, json={"code": 200, "message": "", "data": {"content": [], "total": 0}}
        )
    )

    created = client.post(
        "/api/endpoints",
        json={
            "name": "网盘",
            "kind": "openlist",
            "base_url": "http://openlist.local",
            "credentials": {"token": "openlist-token"},
        },
        headers=auth_headers,
    )

    assert created.status_code == 201, created.text
    body = created.json()
    assert body["capabilities"]["driver"] == "openlist"
    assert body["capabilities"]["playback_url"] is True

    tested = client.post(f"/api/endpoints/{body['id']}/test", headers=auth_headers)
    refreshed = client.post(
        f"/api/endpoints/{body['id']}/refresh-capabilities", headers=auth_headers
    )

    assert tested.status_code == 200
    assert tested.json()["ok"] is True
    assert tested.json()["capabilities"]["concurrency_limit"] == 16
    assert refreshed.status_code == 200
    assert route.calls[0].request.headers["authorization"] == "openlist-token"
