import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.api.schemas import ChangeSetDTO
from app.core.ids import new_id
from app.core.time import utc_now_iso
from fastapi.testclient import TestClient


def _create_movie_library(
    client: TestClient,
    headers: dict[str, str],
    endpoint_id: str,
    root_path: str = "/Movies",
) -> str:
    response = client.post(
        "/api/libraries",
        json={
            "name": "Movies",
            "endpoint_id": endpoint_id,
            "root_path": root_path,
            "media_type": "movie",
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _write(path: Path, content: bytes = b"video", mtime_ms: int = 1_700_000_000_000) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


def _insert_movie(
    db_path,
    library_id: str,
    *,
    name: str,
    file_path: str,
    year: int = 2026,
    status: str = "parsed",
) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'movie', ?, ?, ?, NULL, NULL, NULL, NULL, ?, 90, "
            "'tmdb', '1', ?, ?, ?)",
            (
                item_id,
                library_id,
                f"/{name}",
                name,
                year,
                status,
                json.dumps({"title": name, "year": year}),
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


def _insert_episode(db_path, library_id: str) -> str:
    item_id = new_id("item_")
    now = utc_now_iso()
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'episode', '/Show/e01.mkv', NULL, NULL, 1, 1, 1, NULL, "
            "'parsed', NULL, NULL, NULL, '{}', ?, ?)",
            (item_id, library_id, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return item_id


def _insert_tree(db_path, library_id: str) -> dict[str, str]:
    now = utc_now_iso()
    tv = new_id("item_")
    season = new_id("item_")
    episode = new_id("item_")
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, NULL, 'tv', '/Show', '剧集', 2026, NULL, NULL, NULL, NULL, "
            "'planned', 90, 'tmdb', '1', '{\"title\":\"剧集\"}', ?, ?)",
            (tv, library_id, now, now),
        )
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'season', '/Show/Season 01', NULL, NULL, 1, NULL, NULL, "
            "NULL, 'planned', NULL, NULL, NULL, '{}', ?, ?)",
            (season, library_id, tv, now, now),
        )
        connection.execute(
            "INSERT INTO media_items (id, library_id, parent_id, kind, source_path, "
            "parsed_title, year, season, episode_start, episode_end, fingerprint, status, "
            "confidence, match_provider, match_id, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, 'episode', '/Show/Season 01/e01.mkv', NULL, NULL, 1, 1, 1, "
            "NULL, 'planned', NULL, NULL, NULL, '{}', ?, ?)",
            (episode, library_id, season, now, now),
        )
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_tree', ?, 'planned', 'review_all', '{}', ?)",
            (library_id, now),
        )
        for op_id, item_id, target in (
            ("op_tv", tv, "/Show"),
            ("op_episode", episode, "/Show/Season 01/e01.mkv"),
        ):
            connection.execute(
                "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
                "source_path, target_path, payload_json, confidence, status, "
                "created_at, updated_at) VALUES (?, 'cs_tree', ?, 'move', 'video', "
                "'/src.mkv', ?, '{}', 90, 'pending', ?, ?)",
                (op_id, item_id, target, now, now),
            )
        connection.commit()
    finally:
        connection.close()
    return {"tv": tv, "season": season, "episode": episode}


def test_changeset_includes_item_summaries_and_ancestors(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    library: dict[str, str],
) -> None:
    ids = _insert_tree(settings.db_path, library["library_id"])

    response = client.get("/api/changesets/cs_tree", headers=auth_headers)

    assert response.status_code == 200, response.text
    items = {item["id"]: item for item in response.json()["items"]}
    assert set(ids.values()) <= set(items)
    assert items[ids["episode"]]["parent_id"] == ids["season"]
    assert items[ids["tv"]]["season_count"] == 1
    assert items[ids["tv"]]["episode_count"] == 1


def _plan(
    client: TestClient,
    headers: dict[str, str],
    library_id: str,
    item_ids: list[str] | None = None,
) -> Any:
    body: dict[str, Any] = {"library_id": library_id}
    if item_ids is not None:
        body["item_ids"] = item_ids
    return client.post("/api/changesets", json=body, headers=headers)


def test_create_change_set_and_operations(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "泥面人" / "old.mkv")
    _insert_movie(
        settings.db_path,
        movie_library,
        name="泥面人",
        file_path="/泥面人/old.mkv",
    )

    response = _plan(client, auth_headers, movie_library)

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["id"].startswith("cs_")
    assert body["status"] == "planned"
    assert body["policy"] == "review_all"
    assert body["stats"] == {
        "selected": 2,
        "items": 1,
        "ops": 2,
        "skipped_noop": 0,
        "auto": 0,
        "review": 2,
    }
    assert [op["kind"] for op in body["operations"]] == ["mkdir", "move"]
    move = body["operations"][1]
    assert move["target_path"] == "/泥面人 (2026)/泥面人 (2026).mkv"
    assert move["reason"] == "按命名模板整理"
    assert move["status"] == "pending"

    listing = client.get(f"/api/changesets?library_id={movie_library}")
    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["id"] == body["id"]

    detail = client.get(f"/api/changesets/{body['id']}")
    assert detail.status_code == 200
    assert detail.json()["operations"][1]["source_path"] == "/泥面人/old.mkv"


def test_no_changes_returns_409(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv")
    _insert_movie(
        settings.db_path,
        movie_library,
        name="泥面人",
        file_path="/泥面人 (2026)/泥面人 (2026).mkv",
    )

    response = _plan(client, auth_headers, movie_library)

    assert response.status_code == 409
    assert response.json()["code"] == "NO_CHANGES"


def test_all_preflight_failures_return_422(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _insert_movie(
        settings.db_path,
        movie_library,
        name="泥面人",
        file_path="/泥面人/missing.mkv",
    )

    response = _plan(client, auth_headers, movie_library)

    assert response.status_code == 422
    assert response.json()["code"] == "PREFLIGHT_FAILED"


def test_multi_select_limits_plan(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    for name in ("A", "B"):
        _write(media_root / "Movies" / name / "old.mkv")
    first = _insert_movie(
        settings.db_path, movie_library, name="A", file_path="/A/old.mkv", year=2020
    )
    _insert_movie(
        settings.db_path, movie_library, name="B", file_path="/B/old.mkv", year=2021
    )

    response = _plan(client, auth_headers, movie_library, item_ids=[first])

    assert response.status_code == 201
    body = response.json()
    assert body["stats"]["items"] == 1
    targets = [op["target_path"] or "" for op in body["operations"]]
    assert all("/B" not in target for target in targets)


def test_selecting_episode_is_rejected(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    library: dict[str, str],
) -> None:
    episode = _insert_episode(settings.db_path, library["library_id"])

    response = _plan(client, auth_headers, library["library_id"], item_ids=[episode])

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_patch_operation_target_and_enabled(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "泥面人" / "old.mkv")
    _insert_movie(
        settings.db_path, movie_library, name="泥面人", file_path="/泥面人/old.mkv"
    )
    changeset = _plan(client, auth_headers, movie_library).json()
    video = next(op for op in changeset["operations"] if op["role"] == "video")

    updated = client.patch(
        f"/api/changesets/{changeset['id']}/operations/{video['id']}",
        json={"target_path": "/泥面人 (2026)/自定义.mkv"},
        headers=auth_headers,
    )

    assert updated.status_code == 200, updated.text
    assert updated.json()["target_path"] == "/泥面人 (2026)/自定义.mkv"
    assert updated.json()["status"] == "pending"

    disabled = client.patch(
        f"/api/changesets/{changeset['id']}/operations/{video['id']}",
        json={"enabled": False},
        headers=auth_headers,
    )
    assert disabled.status_code == 200
    assert disabled.json()["status"] == "skipped"

    detail = client.get(f"/api/changesets/{changeset['id']}").json()
    assert detail["stats"]["selected"] == 1


def test_patch_requires_a_field_and_csrf(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "泥面人" / "old.mkv")
    _insert_movie(
        settings.db_path, movie_library, name="泥面人", file_path="/泥面人/old.mkv"
    )
    changeset = _plan(client, auth_headers, movie_library).json()
    operation = changeset["operations"][-1]

    empty = client.patch(
        f"/api/changesets/{changeset['id']}/operations/{operation['id']}",
        json={},
        headers=auth_headers,
    )
    no_csrf = client.patch(
        f"/api/changesets/{changeset['id']}/operations/{operation['id']}",
        json={"enabled": False},
    )

    assert empty.status_code == 422
    assert empty.json()["code"] == "VALIDATION_ERROR"
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"


def test_patch_conflicting_target_returns_409(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "A" / "old.mkv")
    _write(media_root / "Movies" / "B" / "old.mkv")
    _insert_movie(
        settings.db_path,
        movie_library,
        name="A",
        file_path="/A/old.mkv",
        year=2020,
    )
    _insert_movie(
        settings.db_path,
        movie_library,
        name="B",
        file_path="/B/old.mkv",
        year=2021,
    )
    changeset = _plan(client, auth_headers, movie_library).json()
    moves = [op for op in changeset["operations"] if op["kind"] == "move"]
    assert len(moves) == 2
    first, second = moves

    response = client.patch(
        f"/api/changesets/{changeset['id']}/operations/{first['id']}",
        json={"target_path": second["target_path"]},
        headers=auth_headers,
    )

    assert response.status_code == 409, response.text
    body = response.json()
    assert body["code"] == "PATH_CONFLICT"
    assert second["id"] in body["message"]
    detail = client.get(f"/api/changesets/{changeset['id']}").json()
    stored = next(op for op in detail["operations"] if op["id"] == first["id"])
    assert stored["target_path"] == first["target_path"]
    assert stored["status"] == "pending"


def test_changeset_not_found(client: TestClient) -> None:
    response = client.get("/api/changesets/cs_missing")

    assert response.status_code == 404
    assert response.json()["code"] == "NOT_FOUND"


def _wait_for_changeset(
    client: TestClient,
    changeset_id: str,
    statuses: set[str],
    timeout: float = 10,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        response = client.get(f"/api/changesets/{changeset_id}")
        assert response.status_code == 200, response.text
        body = response.json()
        if body["status"] in statuses:
            return body
        time.sleep(0.02)
    raise AssertionError(f"changeset did not reach {statuses}")


def test_undone_operation_status_is_served(
    client: TestClient,
    auth_headers: dict[str, str],
    settings,
    media_root: Path,
    library: dict[str, str],
) -> None:
    movie_library = _create_movie_library(
        client, auth_headers, library["endpoint_id"]
    )
    _write(media_root / "Movies" / "泥面人" / "old.mkv")
    _insert_movie(
        settings.db_path,
        movie_library,
        name="泥面人",
        file_path="/泥面人/old.mkv",
    )
    planned = _plan(client, auth_headers, movie_library)
    assert planned.status_code == 201, planned.text
    changeset_id = planned.json()["id"]

    applied = client.post(
        f"/api/changesets/{changeset_id}/apply", headers=auth_headers
    )
    assert applied.status_code == 202, applied.text
    _wait_for_changeset(client, changeset_id, {"applied", "partially_applied", "failed"})

    undone = client.post(
        f"/api/changesets/{changeset_id}/undo", headers=auth_headers
    )
    assert undone.status_code == 202, undone.text
    restored = _wait_for_changeset(
        client, changeset_id, {"undone", "partially_applied", "failed"}
    )
    assert restored["status"] == "undone"
    assert restored["operations"]
    assert all(op["status"] == "undone" for op in restored["operations"])

    detail = client.get(
        f"/api/changesets/{changeset_id}", headers=auth_headers
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert all(op["status"] == "undone" for op in body["operations"])
    ChangeSetDTO.model_validate(body)
