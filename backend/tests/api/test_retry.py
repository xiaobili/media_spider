"""Retry API tests for runs and change sets (M6 Task 4)."""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.core.ids import new_id
from app.core.time import utc_now_iso
from fastapi.testclient import TestClient


def _insert_run(
    db_path: Path, library_id: str, *, status: str, scan_mode: str = "incremental"
) -> str:
    run_id = new_id("run_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stage, "
            "stats_json, created_at, started_at, finished_at, scope_item_id) "
            "VALUES (?, ?, 'identify', ?, ?, 'done', '{}', ?, ?, ?, NULL)",
            (run_id, library_id, scan_mode, status, now, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return run_id


def _insert_failed_changeset(
    db_path: Path,
    library_id: str,
    *,
    changeset_status: str = "failed",
    ops: list[dict[str, Any]] | None = None,
) -> tuple[str, list[str]]:
    changeset_id = new_id("cs_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, created_at) "
            "VALUES (?, ?, ?, 'review_all', '{}', ?)",
            (changeset_id, library_id, changeset_status, now),
        )
        op_ids = []
        for op in ops or []:
            op_id = new_id("op_")
            op_ids.append(op_id)
            connection.execute(
                "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
                "source_path, target_path, payload_json, confidence, status, error, "
                "applied_at, created_at, updated_at) "
                "VALUES (?, ?, NULL, ?, ?, NULL, ?, ?, 90, ?, ?, NULL, ?, ?)",
                (
                    op_id,
                    changeset_id,
                    op["kind"],
                    op.get("role"),
                    op["target_path"],
                    json.dumps(op.get("payload", {})),
                    op.get("status", "failed"),
                    op.get("error", "boom"),
                    now,
                    now,
                ),
            )
        connection.commit()
    finally:
        connection.close()
    return changeset_id, op_ids


def _wait(
    client: TestClient, changeset_id: str, statuses: set[str], timeout: float = 10
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/changesets/{changeset_id}")
        assert response.status_code == 200
        body = response.json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"changeset did not reach {statuses}")


def test_retry_failed_run_creates_new_run(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    run_id = _insert_run(settings.db_path, library["library_id"], status="failed")

    response = client.post(f"/api/runs/{run_id}/retry", headers=auth_headers)

    assert response.status_code == 202, response.text
    assert response.json()["id"] != run_id
    assert client.get(f"/api/runs/{response.json()['id']}").status_code == 200


def test_retry_completed_run_is_rejected(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    run_id = _insert_run(settings.db_path, library["library_id"], status="completed")

    response = client.post(f"/api/runs/{run_id}/retry", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["code"] == "RUN_STATE_INVALID"


def test_retry_changeset_resets_failed_ops_and_applies(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
    library: dict[str, str],
) -> None:
    changeset_id, op_ids = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        ops=[
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/retry.nfo",
                "payload": {"content": "<movie />", "reason": "retry", "gate": "review"},
            }
        ],
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 202, response.text
    final = _wait(client, changeset_id, {"applied", "partially_applied", "failed"})
    assert final["status"] == "applied"
    retried = next(op for op in final["operations"] if op["id"] == op_ids[0])
    assert retried["status"] == "applied"
    assert (media_root / "TV" / "retry.nfo").exists()


def test_retry_changeset_without_failed_ops_is_409(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    changeset_id, _ = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        changeset_status="partially_applied",
        ops=[
            {
                "kind": "write_text",
                "target_path": "/pending.nfo",
                "payload": {"content": "<x />", "gate": "review"},
                "status": "pending",
            }
        ],
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "CHANGESET_STATE_INVALID"


def test_retry_skips_disabled_failed_ops(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    changeset_id, _ = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        ops=[
            {
                "kind": "write_text",
                "target_path": "/disabled.nfo",
                "payload": {"content": "<x />", "enabled": False, "gate": "review"},
            }
        ],
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 409


def test_retry_busy_library_leaves_changeset_retryable(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
    library: dict[str, str],
) -> None:
    changeset_id, op_ids = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        ops=[
            {
                "kind": "write_text",
                "target_path": "/busy.nfo",
                "payload": {"content": "<x />", "gate": "review", "enabled": True},
            }
        ],
    )
    _insert_run(settings.db_path, library["library_id"], status="running")

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 409
    body = client.get(f"/api/changesets/{changeset_id}").json()
    assert body["status"] == "failed"
    assert next(op for op in body["operations"] if op["id"] == op_ids[0])["status"] == "failed"

    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "UPDATE runs SET status='completed' WHERE library_id=? AND status='running'",
            (library["library_id"],),
        )
        connection.commit()
    finally:
        connection.close()

    retried = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )
    assert retried.status_code == 202, retried.text
    assert _wait(client, changeset_id, {"applied"})["status"] == "applied"


def test_retry_partial_leaves_review_queue(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
    library: dict[str, str],
) -> None:
    changeset_id, op_ids = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        changeset_status="partially_applied",
        ops=[
            {
                "kind": "write_text",
                "target_path": "/retried.nfo",
                "payload": {"content": "<x />", "gate": "auto", "enabled": True},
            },
            {
                "kind": "write_text",
                "target_path": "/review.nfo",
                "payload": {"content": "<y />", "gate": "review", "enabled": True},
                "status": "pending",
            },
        ],
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 202, response.text
    final = _wait(client, changeset_id, {"partially_applied", "applied"})
    assert final["status"] == "partially_applied"
    assert next(op for op in final["operations"] if op["id"] == op_ids[0])["status"] == "applied"
    assert next(op for op in final["operations"] if op["id"] == op_ids[1])["status"] == "pending"


def test_retry_ignores_undone_operations(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
    library: dict[str, str],
) -> None:
    changeset_id, op_ids = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        ops=[
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/retry-with-undone.nfo",
                "payload": {"content": "<movie />", "reason": "retry", "gate": "review"},
                "status": "failed",
                "error": "boom",
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/already-undone.nfo",
                "payload": {
                    "content": "<old />",
                    "reason": "undone",
                    "gate": "review",
                    "enabled": True,
                },
                "status": "undone",
                "error": None,
            },
        ],
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/retry", headers=auth_headers
    )

    assert response.status_code == 202, response.text
    deadline = time.monotonic() + 10
    status = "applying"
    while time.monotonic() < deadline:
        connection = sqlite3.connect(settings.db_path)
        try:
            row = connection.execute(
                "SELECT status FROM change_sets WHERE id = ?", (changeset_id,)
            ).fetchone()
        finally:
            connection.close()
        status = row[0] if row else ""
        if status != "applying":
            break
        time.sleep(0.02)
    assert status == "partially_applied"

    connection = sqlite3.connect(settings.db_path)
    try:
        rows = connection.execute(
            "SELECT id, status FROM change_ops WHERE changeset_id = ?",
            (changeset_id,),
        ).fetchall()
    finally:
        connection.close()
    statuses = dict(rows)
    assert statuses[op_ids[0]] == "applied"
    assert statuses[op_ids[1]] == "undone"


def test_retry_requires_csrf(client: TestClient, settings: Any, library: dict[str, str]) -> None:
    changeset_id, _ = _insert_failed_changeset(
        settings.db_path,
        library["library_id"],
        ops=[
            {
                "kind": "write_text",
                "target_path": "/csrf.nfo",
                "payload": {"content": "<x />", "enabled": True},
            }
        ],
    )

    response = client.post(f"/api/changesets/{changeset_id}/retry")

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"
