import json
import sqlite3
import time
from typing import Any

from app.core.ids import new_id
from app.core.time import utc_now_iso
from fastapi.testclient import TestClient


def _insert_run(
    db_path, library_id: str, *, status: str = "completed", stage: str = "done"
) -> str:
    run_id = new_id("run_")
    now = utc_now_iso()
    terminal = status in {"completed", "failed", "cancelled", "interrupted"}
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stage, "
            "stats_json, created_at, started_at, finished_at) "
            "VALUES (?, ?, 'identify', 'incremental', ?, ?, ?, ?, ?, ?)",
            (
                run_id,
                library_id,
                status,
                stage,
                json.dumps({"scanned": 0}),
                now,
                now,
                now if terminal else None,
            ),
        )
        connection.commit()
    finally:
        connection.close()
    return run_id


def _wait_terminal(client: TestClient, run_id: str, timeout: float = 10.0) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        body = response.json()
        if body["status"] in {"completed", "failed", "cancelled", "interrupted"}:
            return body
        time.sleep(0.02)
    raise AssertionError("run did not finish")


def test_create_list_and_get_run(
    client: TestClient, auth_headers: dict[str, str], library: dict[str, str]
) -> None:
    response = client.post(
        "/api/runs",
        json={"library_id": library["library_id"]},
        headers=auth_headers,
    )

    assert response.status_code == 202
    body = response.json()
    assert body["id"].startswith("run_")
    assert body["status"] == "queued"
    assert body["scan_mode"] == "incremental"
    assert body["events_url"] == f"/api/runs/{body['id']}/events"

    finished = _wait_terminal(client, body["id"])
    assert finished["stage"] == "done"
    assert finished["stats"]["scanned"] == 0

    listing = client.get(
        f"/api/runs?library_id={library['library_id']}&status=completed"
    )
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["id"] == body["id"]

    detail = client.get(f"/api/runs/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["library_id"] == library["library_id"]


def test_library_compat_run_entry(
    client: TestClient, auth_headers: dict[str, str], library: dict[str, str]
) -> None:
    response = client.post(
        f"/api/libraries/{library['library_id']}/runs",
        json={"scan_mode": "full"},
        headers=auth_headers,
    )

    assert response.status_code == 202
    assert response.json()["scan_mode"] == "full"


def test_cancel_completed_run_is_rejected(
    client: TestClient, auth_headers: dict[str, str], settings, library: dict[str, str]
) -> None:
    run_id = _insert_run(settings.db_path, library["library_id"], status="completed")

    response = client.post(f"/api/runs/{run_id}/cancel", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["code"] == "RUN_NOT_CANCELLABLE"


def test_cancel_running_run_returns_accepted(
    client: TestClient, auth_headers: dict[str, str], settings, library: dict[str, str]
) -> None:
    run_id = _insert_run(settings.db_path, library["library_id"], status="running", stage="scan")

    response = client.post(f"/api/runs/{run_id}/cancel", headers=auth_headers)

    assert response.status_code == 202
    assert response.json() == {"id": run_id, "status": "running"}


def test_create_run_requires_csrf(
    client: TestClient, library: dict[str, str]
) -> None:
    response = client.post("/api/runs", json={"library_id": library["library_id"]})

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_runs_require_session(settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.get("/api/runs")

    assert response.status_code == 401
