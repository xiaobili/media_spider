"""API contract tests for operation gate exposure (M5 Task 3)."""

import json
import sqlite3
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


def _insert_movie(db_path, library_id: str, *, name: str, confidence: int) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'movie', ?, ?, 2026, NULL, NULL, NULL, NULL, 'matched', "
            "?, 'tmdb', '1', ?, ?, ?)",
            (
                item_id,
                library_id,
                f"/{name}",
                name,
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


def test_changeset_operations_expose_gate(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    media_root: Path,
) -> None:
    _write(media_root / "Movies" / "A" / "old.mkv")
    endpoint = client.post(
        "/api/endpoints",
        json={"name": "local", "kind": "local", "base_url": str(media_root)},
        headers=auth_headers,
    )
    assert endpoint.status_code == 201, endpoint.text
    library = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint.json()["id"],
            "root_path": "/Movies",
            "media_type": "movie",
            "apply_policy": "auto",
            "auto_threshold": 90,
            "review_threshold": 60,
        },
        headers=auth_headers,
    )
    assert library.status_code == 201, library.text
    library_id = library.json()["id"]
    item_id = _insert_movie(settings.db_path, library_id, name="A", confidence=95)

    changeset = client.post(
        "/api/changesets", json={"library_id": library_id}, headers=auth_headers
    )

    assert changeset.status_code == 201, changeset.text
    body = changeset.json()
    assert body["stats"]["auto"] >= 1
    video = next(
        op for op in body["operations"] if op["item_id"] == item_id and op["kind"] == "move"
    )
    assert video["gate"] == "auto"
