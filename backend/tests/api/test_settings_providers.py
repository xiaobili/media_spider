import json
import sqlite3
from typing import Any

from app.core.crypto import SecretCipher
from fastapi.testclient import TestClient


def _provider_row(client: TestClient, provider: str) -> dict[str, Any]:
    connection = sqlite3.connect(client.app.state.settings.db_path)
    try:
        row = connection.execute(
            "SELECT credentials_enc FROM provider_configs WHERE provider = ?",
            (provider,),
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    cipher = SecretCipher(client.app.state.secret_key)
    return json.loads(cipher.decrypt(row[0])) if row[0] else {}


def test_put_provider_encrypts_and_masks_secret(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/providers",
        json={
            "provider": "tmdb",
            "enabled": True,
            "priority": 10,
            "api_key": "abcd1234",
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "tmdb"
    assert body["enabled"] is True
    assert body["priority"] == 10
    assert body["credentials_configured"] is True
    assert body["credentials_masked"] == "••••1234"
    assert _provider_row(client, "tmdb") == {"api_key": "abcd1234"}


def test_empty_secret_keeps_existing_and_null_clears(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    client.put(
        "/api/settings/providers",
        json={"provider": "tmdb", "api_key": "abcd1234"},
        headers=auth_headers,
    )

    kept = client.put(
        "/api/settings/providers",
        json={"provider": "tmdb", "api_key": ""},
        headers=auth_headers,
    )
    assert kept.json()["credentials_configured"] is True
    assert _provider_row(client, "tmdb") == {"api_key": "abcd1234"}

    cleared = client.put(
        "/api/settings/providers",
        json={"provider": "tmdb", "api_key": None},
        headers=auth_headers,
    )
    assert cleared.json()["credentials_configured"] is False
    assert _provider_row(client, "tmdb") == {}


def test_bangumi_access_token_is_stored_as_token(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/providers",
        json={"provider": "bangumi", "access_token": "bg-token"},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["credentials_configured"] is True
    assert _provider_row(client, "bangumi") == {"token": "bg-token"}


def test_provider_specific_secret_fields_are_rejected(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/providers",
        json={"provider": "tmdb", "token": "not-tmdb"},
        headers=auth_headers,
    )

    assert response.status_code == 422


def test_provider_update_requires_csrf(client: TestClient) -> None:
    response = client.put(
        "/api/settings/providers",
        json={"provider": "tmdb", "enabled": True},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"
