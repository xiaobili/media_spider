"""API tests for Emby settings persistence and masking (M4 Task 5)."""

import json
import sqlite3

from app.core.crypto import SecretCipher
from fastapi.testclient import TestClient

BASE = "http://emby.local:8096"


def _emby_row(client: TestClient) -> dict:
    path = client.app.state.settings.db_path
    connection = sqlite3.connect(path)
    try:
        row = connection.execute(
            "select value_json from settings where key = 'emby'"
        ).fetchone()
    finally:
        connection.close()
    return json.loads(row[0]) if row is not None else {}


def test_put_emby_encrypts_key_and_masks_response(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/emby",
        json={
            "base_url": BASE,
            "api_key": "abcd1234",
            "library_mappings": [
                {
                    "library_id": "lib_1",
                    "emby_library": "Movies",
                    "emby_item_id": "42",
                }
            ],
            "path_mappings": [
                {"source_prefix": "/mnt/media", "target_prefix": "/data/media"}
            ],
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["base_url"] == BASE
    assert payload["api_key_configured"] is True
    assert payload["api_key_masked"] == "••••1234"
    assert payload["library_mappings"] == [
        {"library_id": "lib_1", "emby_library": "Movies", "emby_item_id": "42"}
    ]
    assert payload["path_mappings"] == [
        {"source_prefix": "/mnt/media", "target_prefix": "/data/media"}
    ]

    row = _emby_row(client)
    assert row["api_key_enc"] != "abcd1234"
    cipher = SecretCipher(client.app.state.secret_key)
    assert cipher.decrypt(row["api_key_enc"]) == "abcd1234"


def test_path_mappings_are_normalized_and_optional(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/emby",
        json={
            "path_mappings": [
                {"source_prefix": "/mnt/media/", "target_prefix": "/data/media/"}
            ]
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["path_mappings"] == [
        {"source_prefix": "/mnt/media", "target_prefix": "/data/media"}
    ]


def test_get_settings_returns_emby_mask(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    client.put(
        "/api/settings/emby",
        json={"base_url": BASE, "api_key": "abcd1234"},
        headers=auth_headers,
    )

    response = client.get("/api/settings")

    assert response.status_code == 200, response.text
    emby = response.json()["emby"]
    assert emby["base_url"] == BASE
    assert emby["api_key_configured"] is True
    assert emby["api_key_masked"] == "••••1234"


def test_empty_api_key_keeps_existing_secret(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    client.put(
        "/api/settings/emby",
        json={"base_url": BASE, "api_key": "abcd1234"},
        headers=auth_headers,
    )

    response = client.put(
        "/api/settings/emby",
        json={"base_url": BASE, "api_key": ""},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json()["api_key_configured"] is True
    assert response.json()["api_key_masked"] == "••••1234"


def test_null_api_key_clears_secret(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    client.put(
        "/api/settings/emby",
        json={"base_url": BASE, "api_key": "abcd1234"},
        headers=auth_headers,
    )

    response = client.put(
        "/api/settings/emby",
        json={"api_key": None},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["base_url"] == BASE
    assert payload["api_key_configured"] is False
    assert payload["api_key_masked"] is None
    assert _emby_row(client)["api_key_enc"] is None


def test_put_emby_requires_csrf(client: TestClient) -> None:
    response = client.put("/api/settings/emby", json={"api_key": "abcd1234"})

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_invalid_base_url_is_rejected(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/emby",
        json={"base_url": "ftp://emby.local"},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
