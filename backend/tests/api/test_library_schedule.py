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


class RecordingScheduler:
    def __init__(self) -> None:
        self.synced: list[str] = []
        self.removed: list[str] = []

    def sync_library(self, library) -> None:
        self.synced.append(library.id)

    def remove_library(self, library_id: str) -> None:
        self.removed.append(library_id)


def test_unrelated_patch_does_not_resync_scheduler(
    client: TestClient,
    auth_headers: dict[str, str],
    media_root: Path,
    app,
    monkeypatch,
) -> None:
    fake = RecordingScheduler()
    monkeypatch.setattr(app.state, "scheduler", fake)
    endpoint_id = _endpoint(client, auth_headers, media_root)
    created = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": "/Movies",
            "media_type": "movie",
            "schedule": {"enabled": True, "interval_minutes": 30},
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    library_id = created.json()["id"]
    fake.synced.clear()

    renamed = client.patch(
        f"/api/libraries/{library_id}",
        json={"name": "Renamed"},
        headers=auth_headers,
    )
    assert renamed.status_code == 200, renamed.text
    assert fake.synced == []

    rescheduled = client.patch(
        f"/api/libraries/{library_id}",
        json={"schedule": {"enabled": True, "interval_minutes": 45}},
        headers=auth_headers,
    )
    assert rescheduled.status_code == 200, rescheduled.text
    assert fake.synced == [library_id]
