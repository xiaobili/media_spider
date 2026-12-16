import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.core.ids import new_id
from app.core.time import utc_now_iso
from fastapi.testclient import TestClient


def _create_movie_library(
    client: TestClient, headers: dict[str, str], endpoint_id: str
) -> str:
    response = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": "/Movies",
            "media_type": "movie",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _write(path: Path, content: bytes = b"video") -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))


def _insert_movie(
    db_path,
    library_id: str,
    *,
    name: str,
    file_path: str,
) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'movie', ?, ?, 2026, NULL, NULL, NULL, NULL, 'matched', "
            "90, 'tmdb', '1', ?, ?, ?)",
            (
                item_id,
                library_id,
                f"/{name}",
                name,
                json.dumps({"title": name, "year": 2026}),
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO media_files (id, item_id, path, role, size, mtime_ms, hash, "
            "last_seen_at, missing_since, created_at, updated_at) "
            "VALUES (?, ?, ?, 'video', 5, 1700000000000, NULL, ?, NULL, ?, ?)",
            (new_id("file_"), item_id, file_path, now, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return item_id


def _insert_running_run(db_path, library_id: str) -> str:
    run_id = new_id("run_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO runs (id, library_id, kind, scan_mode, status, stage, "
            "stats_json, created_at, started_at, finished_at) "
            "VALUES (?, ?, 'identify', 'incremental', 'running', 'scan', '{}', ?, ?, NULL)",
            (run_id, library_id, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return run_id


def _insert_applying_changeset(db_path, library_id: str) -> str:
    changeset_id = new_id("cs_")
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, created_at) "
            "VALUES (?, ?, 'applying', 'review_all', '{}', ?)",
            (changeset_id, library_id, utc_now_iso()),
        )
        connection.commit()
    finally:
        connection.close()
    return changeset_id


def _plan(client: TestClient, headers: dict[str, str], library_id: str) -> dict[str, Any]:
    response = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=headers
    )
    assert response.status_code == 201, response.text
    return response.json()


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


def _setup_movie(
    client: TestClient,
    headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
    *,
    name: str = "泥面人",
) -> tuple[str, str, str]:
    movie_library = _create_movie_library(client, headers, library["endpoint_id"])
    _write(media_root / "Movies" / name / "old.mkv")
    item_id = _insert_movie(
        settings.db_path, movie_library, name=name, file_path=f"/{name}/old.mkv"
    )
    changeset = _plan(client, headers, movie_library)
    return movie_library, item_id, changeset["id"]


def test_apply_and_undo_flow(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    _, item_id, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )

    applied = client.post(f"/api/changesets/{changeset_id}/apply", headers=auth_headers)

    assert applied.status_code == 202
    assert applied.json() == {"id": changeset_id, "status": "applying"}
    finished = _wait(client, changeset_id, {"applied", "partially_applied", "failed"})
    assert finished["status"] == "applied"
    assert (media_root / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()
    item = client.get(f"/api/items/{item_id}").json()
    assert item["source_path"] == "/泥面人 (2026)"
    assert item["status"] == "applied"
    assert all(op["status"] == "applied" for op in finished["operations"])

    undone = client.post(f"/api/changesets/{changeset_id}/undo", headers=auth_headers)

    assert undone.status_code == 202
    assert undone.json() == {"id": changeset_id, "status": "undoing"}
    restored = _wait(client, changeset_id, {"undone", "partially_applied", "failed"})
    assert restored["status"] == "undone"
    assert (media_root / "Movies" / "泥面人" / "old.mkv").exists()
    item = client.get(f"/api/items/{item_id}").json()
    assert item["source_path"] == "/泥面人"
    assert item["status"] == "matched"
    assert all(op["status"] == "pending" for op in restored["operations"])


def test_apply_subset_expands_mkdir_prerequisite(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    _, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )
    changeset = client.get(f"/api/changesets/{changeset_id}").json()
    move = next(op for op in changeset["operations"] if op["kind"] == "move")

    response = client.post(
        f"/api/changesets/{changeset_id}/apply",
        json={"op_ids": [move["id"]]},
        headers=auth_headers,
    )

    assert response.status_code == 202, response.text
    finished = _wait(client, changeset_id, {"applied", "partially_applied", "failed"})
    assert finished["status"] == "applied"
    assert all(op["status"] == "applied" for op in finished["operations"])


def test_apply_twice_is_rejected(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    _, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )
    client.post(f"/api/changesets/{changeset_id}/apply", headers=auth_headers)
    _wait(client, changeset_id, {"applied"})

    response = client.post(
        f"/api/changesets/{changeset_id}/apply", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "CHANGESET_STATE_INVALID"


def test_undo_planned_changeset_is_rejected(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    _, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )

    response = client.post(
        f"/api/changesets/{changeset_id}/undo", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "CHANGESET_STATE_INVALID"


def test_apply_blocked_by_active_run(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )
    _insert_running_run(settings.db_path, movie_library)

    response = client.post(
        f"/api/changesets/{changeset_id}/apply", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "LIBRARY_BUSY"


def test_apply_blocked_by_other_applying_changeset(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )
    _insert_applying_changeset(settings.db_path, movie_library)

    response = client.post(
        f"/api/changesets/{changeset_id}/apply", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "LIBRARY_BUSY"


def test_apply_requires_csrf(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    _, _, changeset_id = _setup_movie(
        client, auth_headers, settings, media_root, library
    )

    response = client.post(f"/api/changesets/{changeset_id}/apply")

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_startup_cleanup_removes_orphan_backup_files(app, settings) -> None:
    backup_dir = settings.backups_files_dir
    backup_dir.mkdir(parents=True, exist_ok=True)
    orphan = backup_dir / "bak_orphan.bin"
    orphan.write_bytes(b"orphan")
    unrelated = backup_dir / "notes.txt"
    unrelated.write_bytes(b"keep")

    with TestClient(app):
        pass

    assert not orphan.exists()
    assert unrelated.exists()


def test_startup_cleanup_failure_is_best_effort(
    app, settings, monkeypatch
) -> None:
    from app.services.backup_service import BackupStore

    async def boom(self) -> int:
        raise RuntimeError("cleanup failed")

    monkeypatch.setattr(BackupStore, "cleanup_orphans", boom)

    with TestClient(app) as test_client:
        response = test_client.get("/api/health")

    assert response.status_code == 200


def test_partial_failure_visible_via_api(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(client, auth_headers, library["endpoint_id"])
    for name in ("Good", "Bad"):
        _write(media_root / "Movies" / name / "old.mkv")
        _insert_movie(
            settings.db_path, movie_library, name=name, file_path=f"/{name}/old.mkv"
        )
    changeset = _plan(client, auth_headers, movie_library)
    (media_root / "Movies" / "Bad" / "old.mkv").unlink()

    client.post(f"/api/changesets/{changeset['id']}/apply", headers=auth_headers)
    finished = _wait(
        client,
        changeset["id"],
        {"applied", "partially_applied", "failed"},
    )

    assert finished["status"] == "partially_applied"
    failed = [op for op in finished["operations"] if op["status"] == "failed"]
    assert failed and failed[0]["error"] == "源文件不存在"
