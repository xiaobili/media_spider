"""API tests for auto-applying gated operations (M5 Task 4)."""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.core.ids import new_id
from app.core.time import utc_now_iso
from fastapi.testclient import TestClient


def _write(path: Path) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


def _create_movie_library(
    client: TestClient,
    headers: dict[str, str],
    endpoint_id: str,
    *,
    apply_policy: str = "auto",
) -> str:
    response = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": "/Movies",
            "media_type": "movie",
            "apply_policy": apply_policy,
            "auto_threshold": 90,
            "review_threshold": 60,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _insert_movie(
    db_path,
    library_id: str,
    *,
    name: str,
    confidence: int,
    status: str = "matched",
) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'movie', ?, ?, 2026, NULL, NULL, NULL, NULL, ?, "
            "?, 'tmdb', '1', ?, ?, ?)",
            (
                item_id,
                library_id,
                f"/{name}",
                name,
                status,
                confidence,
                json.dumps({"title": name, "year": 2026}),
                now,
                now,
            ),
        )
        connection.execute(
            "INSERT INTO media_files (id, item_id, path, role, size, mtime_ms, hash, "
            "last_seen_at, missing_since, created_at, updated_at) "
            "VALUES (?, ?, ?, 'video', 5, 1700000000000, NULL, ?, NULL, ?, ?)",
            (new_id("file_"), item_id, f"/{name}/old.mkv", now, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return item_id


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


def _setup(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
    *,
    apply_policy: str = "auto",
) -> tuple[str, str]:
    endpoint = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(media_root)},
        headers=auth_headers,
    )
    assert endpoint.status_code == 201, endpoint.text
    library_id = _create_movie_library(
        client, auth_headers, endpoint.json()["id"], apply_policy=apply_policy
    )
    return library_id, settings.db_path


def test_auto_library_applies_high_confidence_ops(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
) -> None:
    _write(media_root / "Movies" / "泥面人" / "old.mkv")
    library_id, db_path = _setup(client, auth_headers, settings, media_root)
    _insert_movie(db_path, library_id, name="泥面人", confidence=95)

    response = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=auth_headers
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["policy"] == "auto"
    assert body["stats"]["auto"] >= 1
    final = _wait(client, body["id"], {"applied", "partially_applied", "failed"})
    assert final["status"] == "applied"
    assert (media_root / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()


def test_mixed_confidence_leaves_review_queue(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
) -> None:
    _write(media_root / "Movies" / "A" / "old.mkv")
    _write(media_root / "Movies" / "B" / "old.mkv")
    library_id, db_path = _setup(client, auth_headers, settings, media_root)
    _insert_movie(db_path, library_id, name="A", confidence=95)
    low_id = _insert_movie(db_path, library_id, name="B", confidence=70)

    response = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=auth_headers
    )
    assert response.status_code == 201, response.text
    changeset_id = response.json()["id"]

    final = _wait(client, changeset_id, {"applied", "partially_applied", "failed"})
    assert final["status"] == "partially_applied"
    assert (media_root / "Movies" / "A (2026)" / "A (2026).mkv").exists()
    assert (media_root / "Movies" / "B" / "old.mkv").exists()
    low_video = next(
        op
        for op in final["operations"]
        if op["item_id"] == low_id and op["kind"] == "move"
    )
    assert low_video["gate"] == "review"
    assert low_video["status"] == "pending"

    applied = client.post(
        f"/api/changesets/{changeset_id}/apply", headers=auth_headers
    )
    assert applied.status_code == 202, applied.text
    assert _wait(client, changeset_id, {"applied"})["status"] == "applied"
    assert (media_root / "Movies" / "B (2026)" / "B (2026).mkv").exists()


def test_needs_review_item_is_not_auto_applied(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
) -> None:
    _write(media_root / "Movies" / "A" / "old.mkv")
    library_id, db_path = _setup(client, auth_headers, settings, media_root)
    _insert_movie(db_path, library_id, name="A", confidence=100, status="needs_review")

    response = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=auth_headers
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "planned"
    assert body["stats"]["auto"] == 0
    assert (media_root / "Movies" / "A" / "old.mkv").exists()


def test_auto_apply_skipped_when_library_busy(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
) -> None:
    _write(media_root / "Movies" / "A" / "old.mkv")
    library_id, db_path = _setup(client, auth_headers, settings, media_root)
    _insert_movie(db_path, library_id, name="A", confidence=95)
    _insert_applying_changeset(db_path, library_id)

    response = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=auth_headers
    )

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["status"] == "planned"
    assert body["stats"]["auto"] >= 1
    assert (media_root / "Movies" / "A" / "old.mkv").exists()
