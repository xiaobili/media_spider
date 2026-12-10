"""Library schedule DTO/API tests (M6 Task 1)."""

from pathlib import Path

from fastapi.testclient import TestClient


def _endpoint(client: TestClient, headers: dict[str, str], media_root: Path) -> str:
    response = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(media_root)},
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def test_library_schedule_roundtrip(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    endpoint_id = _endpoint(client, auth_headers, media_root)
    created = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": "/Movies",
            "media_type": "movie",
            "schedule": {
                "enabled": True,
                "mode": "interval",
                "interval_minutes": 30,
            },
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    library_id = created.json()["id"]
    assert created.json()["schedule"] == {
        "enabled": True,
        "mode": "interval",
        "interval_minutes": 30,
        "cron": None,
    }

    patched = client.patch(
        f"/api/libraries/{library_id}",
        json={
            "schedule": {"enabled": True, "mode": "cron", "cron": "*/5 * * * *"}
        },
        headers=auth_headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["schedule"]["mode"] == "cron"
    assert patched.json()["schedule"]["cron"] == "*/5 * * * *"


def test_invalid_schedule_values_are_rejected(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    endpoint_id = _endpoint(client, auth_headers, media_root)

    bad_cron = client.post(
        "/api/libraries",
        json={
            "name": "BadCron",
            "endpoint_id": endpoint_id,
            "root_path": "/BadCron",
            "media_type": "movie",
            "schedule": {"enabled": True, "mode": "cron", "cron": "not a cron"},
        },
        headers=auth_headers,
    )
    assert bad_cron.status_code == 422

    bad_interval = client.post(
        "/api/libraries",
        json={
            "name": "BadInterval",
            "endpoint_id": endpoint_id,
            "root_path": "/BadInterval",
            "media_type": "movie",
            "schedule": {"enabled": True, "interval_minutes": 0},
        },
        headers=auth_headers,
    )
    assert bad_interval.status_code == 422


def test_library_schedule_defaults_off(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    endpoint_id = _endpoint(client, auth_headers, media_root)
    created = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": "/Movies",
            "media_type": "movie",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    assert created.json()["schedule"] == {
        "enabled": False,
        "mode": "interval",
        "interval_minutes": 60,
        "cron": None,
    }
