import sqlite3
from typing import Any

from app.domain.enums import MediaType
from app.pipeline.scraper import override_fingerprint
from fastapi.testclient import TestClient

from tests.api.test_items import _insert_file, _insert_item


def _execute(
    db_path: Any, statement: str, params: tuple[Any, ...] = ()
) -> list[tuple[Any, ...]]:
    connection = sqlite3.connect(db_path)
    try:
        cursor = connection.execute(statement, params)
        rows = cursor.fetchall()
        connection.commit()
        return rows
    finally:
        connection.close()


def _insert_candidate(
    db_path: Any, item_id: str, candidate_id: str = "cand_test"
) -> None:
    _execute(
        db_path,
        "INSERT INTO candidates (id, item_id, provider, provider_id, score, "
        "feature_json, raw_json, selected, created_at) VALUES (?, ?, 'tmdb', '1', 95, "
        "'{}', '{}', 1, '2026-12-10T00:00:00.000Z')",
        (candidate_id, item_id),
    )


def _insert_override(
    db_path: Any, library_id: str, fingerprint: str, override_id: str = "ovr_test"
) -> None:
    _execute(
        db_path,
        "INSERT INTO overrides (id, library_id, fingerprint, provider, provider_id, "
        "payload_json, created_at, updated_at) VALUES (?, ?, ?, 'tmdb', '1', '{}', "
        "'2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
        (override_id, library_id, fingerprint),
    )


def _insert_run(
    db_path: Any,
    library_id: str,
    *,
    run_id: str = "run_test",
    status: str = "queued",
    scope_item_id: str | None = None,
) -> None:
    _execute(
        db_path,
        "INSERT INTO runs (id, library_id, kind, scan_mode, scope_item_id, status, "
        "stats_json, created_at) VALUES (?, ?, 'identify', 'incremental', ?, ?, '{}', "
        "'2026-12-10T00:00:00.000Z')",
        (run_id, library_id, scope_item_id, status),
    )


def _insert_changeset(
    db_path: Any,
    library_id: str,
    *,
    changeset_id: str = "cs_action",
    status: str = "planned",
) -> None:
    _execute(
        db_path,
        "INSERT INTO change_sets (id, library_id, status, policy, stats_json, created_at) "
        "VALUES (?, ?, ?, 'review_all', '{}', '2026-12-10T00:00:00.000Z')",
        (changeset_id, library_id, status),
    )


def _statuses(db_path: Any, item_ids: list[str]) -> dict[str, tuple[str, str | None]]:
    connection = sqlite3.connect(db_path)
    try:
        rows = connection.execute(
            "SELECT id, status, status_before_ignore FROM media_items WHERE id IN "
            f"({','.join('?' for _ in item_ids)})",
            item_ids,
        ).fetchall()
    finally:
        connection.close()
    return {row[0]: (row[1], row[2]) for row in rows}


def test_ignore_restore_movie_preserves_path_and_status(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="needs_review",
    )

    ignored = client.post(f"/api/items/{item_id}/ignore", headers=auth_headers)
    assert ignored.status_code == 200, ignored.text
    assert ignored.json()["status"] == "ignored"
    assert ignored.json()["source_path"] == "/Movies/movie.mkv"
    assert _statuses(settings.db_path, [item_id])[item_id] == (
        "ignored",
        "needs_review",
    )

    restored = client.post(f"/api/items/{item_id}/restore", headers=auth_headers)
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "needs_review"
    assert _statuses(settings.db_path, [item_id])[item_id] == (
        "needs_review",
        None,
    )


def test_ignore_tv_cascades_and_restore_restores_children(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="matched",
    )
    season = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/Show/Season 01",
        parent_id=show,
        season=1,
        status="parsed",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=season,
        season=1,
        episode=1,
        status="needs_review",
    )

    ignored = client.post(f"/api/items/{show}/ignore", headers=auth_headers)

    assert ignored.status_code == 200, ignored.text
    assert _statuses(settings.db_path, [show, season, episode]) == {
        show: ("ignored", "matched"),
        season: ("ignored", "parsed"),
        episode: ("ignored", "needs_review"),
    }

    restored = client.post(f"/api/items/{show}/restore", headers=auth_headers)

    assert restored.status_code == 200, restored.text
    assert _statuses(settings.db_path, [show, season, episode]) == {
        show: ("matched", None),
        season: ("parsed", None),
        episode: ("needs_review", None),
    }


def test_ignore_requires_csrf(
    client: TestClient,
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="parsed",
    )

    response = client.post(f"/api/items/{item_id}/ignore")

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_rescrape_episode_creates_scoped_rescrape_run(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="matched",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=show,
        season=1,
        episode=1,
        status="matched",
    )

    response = client.post(
        f"/api/items/{episode}/rescrape", headers=auth_headers
    )

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["kind"] == "rescrape"
    assert body["scope_item_id"] == show

    connection = sqlite3.connect(settings.db_path)
    try:
        row = connection.execute(
            "SELECT kind, scope_item_id FROM runs WHERE id = ?", (body["id"],)
        ).fetchone()
    finally:
        connection.close()
    assert row == ("rescrape", show)


def _insert_pending_changeset(
    db_path: Any, library_id: str, item_id: str
) -> tuple[str, str]:
    now = "2026-12-10T00:00:00.000Z"
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_test', ?, 'planned', 'review_all', '{}', ?)",
            (library_id, now),
        )
        connection.execute(
            "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
            "source_path, target_path, payload_json, confidence, status, "
            "created_at, updated_at) VALUES ('op_test', 'cs_test', ?, 'move', "
            "'video', '/src.mkv', '/TV/movie.mkv', '{}', 95, 'pending', ?, ?)",
            (item_id, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    return "cs_test", "op_test"


def test_apply_item_starts_changeset(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="planned",
    )
    changeset_id, op_id = _insert_pending_changeset(
        settings.db_path, library["library_id"], item_id
    )
    calls: list[tuple[str, str, list[str]]] = []

    class FakeManager:
        def start_apply(self, cs: str, op_ids: Any) -> None:
            calls.append(("apply", cs, list(op_ids)))

        def start_undo(self, cs: str, op_ids: Any) -> None:
            calls.append(("undo", cs, list(op_ids)))

        async def stop(self) -> None:
            return None

    client.app.state.apply_manager = FakeManager()

    response = client.post(f"/api/items/{item_id}/apply", headers=auth_headers)

    assert response.status_code == 202, response.text
    assert response.json() == {"id": changeset_id, "status": "applying"}
    assert calls == [("apply", changeset_id, [op_id])]


def test_apply_item_without_operations_returns_409(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="planned",
    )

    response = client.post(f"/api/items/{item_id}/apply", headers=auth_headers)

    assert response.status_code == 409
    assert response.json()["code"] == "NO_CHANGES"


def test_rename_episode_moves_video_and_records_changeset(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
    media_root: Any,
) -> None:
    import os

    source = media_root / "TV" / "Show" / "Season 01" / "e01.mkv"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"video")
    os.utime(source, ns=(1_700_000_000_000_000_000, 1_700_000_000_000_000_000))
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="applied",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=show,
        season=1,
        episode=1,
        status="applied",
    )
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "INSERT INTO media_files (id, item_id, path, role, size, mtime_ms, hash, "
            "last_seen_at, missing_since, created_at, updated_at) VALUES "
            "('file_test', ?, '/Show/Season 01/e01.mkv', 'video', 5, "
            "1700000000000, NULL, '2026-01-01T00:00:00.000Z', NULL, "
            "'2026-01-01T00:00:00.000Z', '2026-01-01T00:00:00.000Z')",
            (episode,),
        )
        connection.commit()
    finally:
        connection.close()

    calls: list[tuple[str, list[str]]] = []

    class FakeManager:
        def start_apply(self, _cs: str, op_ids: Any) -> None:
            calls.append(("apply", list(op_ids)))

        def start_undo(self, _cs: str, op_ids: Any) -> None:
            calls.append(("undo", list(op_ids)))

        async def stop(self) -> None:
            return None

    client.app.state.apply_manager = FakeManager()

    response = client.post(
        f"/api/items/{episode}/rename",
        json={"target_path": "/TV/Show/Season 01/New Name.mkv"},
        headers=auth_headers,
    )

    assert response.status_code == 202, response.text
    changeset_id = response.json()["id"]
    assert calls and calls[0][0] == "apply"
    connection = sqlite3.connect(settings.db_path)
    try:
        rows = connection.execute(
            "SELECT kind, target_path FROM change_ops WHERE changeset_id = ?",
            (changeset_id,),
        ).fetchall()
    finally:
        connection.close()
    assert ("rename", "/Show/Season 01/New Name.mkv") in rows


class _RecordingManager:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []

    def start_apply(self, cs: str, op_ids: Any) -> None:
        self.calls.append(("apply", cs, list(op_ids)))

    def start_undo(self, cs: str, op_ids: Any) -> None:
        self.calls.append(("undo", cs, list(op_ids)))

    async def stop(self) -> None:
        return None


def test_apply_item_starts_with_closure_expanded_mkdir(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="planned",
    )
    now = "2026-12-10T00:00:00.000Z"
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_closure', ?, 'planned', 'review_all', '{}', ?)",
            (library["library_id"], now),
        )
        connection.execute(
            "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
            "source_path, target_path, payload_json, confidence, status, "
            "created_at, updated_at) VALUES ('op_mkdir', 'cs_closure', NULL, "
            "'mkdir', NULL, NULL, '/TV/Show', '{}', 90, 'pending', ?, ?)",
            (now, now),
        )
        connection.execute(
            "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
            "source_path, target_path, payload_json, confidence, status, "
            "created_at, updated_at) VALUES ('op_move', 'cs_closure', ?, 'move', "
            "'video', '/src.mkv', '/TV/Show/movie.mkv', '{}', 95, 'pending', ?, ?)",
            (item_id, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    manager = _RecordingManager()
    client.app.state.apply_manager = manager

    response = client.post(f"/api/items/{item_id}/apply", headers=auth_headers)

    assert response.status_code == 202, response.text
    assert manager.calls == [
        ("apply", "cs_closure", ["op_mkdir", "op_move"])
    ]


def test_undo_item_starts_with_closure_expanded_dependent_chain(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="applied",
    )
    now = "2026-12-10T00:00:00.000Z"
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES ('cs_chain', ?, 'applied', 'review_all', '{}', ?)",
            (library["library_id"], now),
        )
        # m1 x->y, m2 y->z: apply runs m2 before m1, undo must handle m1 before m2.
        connection.execute(
            "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
            "source_path, target_path, payload_json, confidence, status, "
            "created_at, updated_at) VALUES ('op_m1', 'cs_chain', NULL, 'move', "
            "'video', '/A/x.mkv', '/A/y.mkv', '{}', 90, 'applied', ?, ?)",
            (now, now),
        )
        connection.execute(
            "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
            "source_path, target_path, payload_json, confidence, status, "
            "created_at, updated_at) VALUES ('op_m2', 'cs_chain', ?, 'move', "
            "'video', '/A/y.mkv', '/A/z.mkv', '{}', 90, 'applied', ?, ?)",
            (item_id, now, now),
        )
        connection.commit()
    finally:
        connection.close()
    manager = _RecordingManager()
    client.app.state.apply_manager = manager

    response = client.post(f"/api/items/{item_id}/undo", headers=auth_headers)

    assert response.status_code == 202, response.text
    assert manager.calls == [
        ("undo", "cs_chain", ["op_m1", "op_m2"])
    ]


def test_rename_requires_csrf(
    client: TestClient,
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="applied",
    )

    response = client.post(
        f"/api/items/{item_id}/rename",
        json={"target_path": "/TV/Movies/new.mkv"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def _insert_history_changeset(
    db_path: Any,
    library_id: str,
    *,
    changeset_id: str,
    created_at: str,
    operations: list[tuple[str, str, str, str]],
) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "INSERT INTO change_sets (id, library_id, status, policy, stats_json, "
            "created_at) VALUES (?, ?, 'planned', 'review_all', '{}', ?)",
            (changeset_id, library_id, created_at),
        )
        for op_id, item_id, kind, target in operations:
            connection.execute(
                "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, "
                "source_path, target_path, payload_json, confidence, status, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, 'video', '/src.mkv', "
                "?, '{}', 90, 'pending', ?, ?)",
                (op_id, changeset_id, item_id, kind, target, created_at, created_at),
            )
        connection.commit()
    finally:
        connection.close()


def test_item_history_groups_changesets_and_includes_ancestors(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="planned",
    )
    season = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/Show/Season 01",
        parent_id=show,
        season=1,
        status="planned",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=season,
        season=1,
        episode=1,
        status="planned",
    )
    _insert_history_changeset(
        settings.db_path,
        library["library_id"],
        changeset_id="cs_old",
        created_at="2026-12-09T10:00:00.000Z",
        operations=[("op_old", episode, "write_text", "/Show/Season 01/e01.nfo")],
    )
    _insert_history_changeset(
        settings.db_path,
        library["library_id"],
        changeset_id="cs_new",
        created_at="2026-12-10T10:00:00.000Z",
        operations=[("op_new", show, "move", "/Show/Season 01/e01.mkv")],
    )

    response = client.get(f"/api/items/{show}/history", headers=auth_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert [entry["changeset"]["id"] for entry in body["entries"]] == [
        "cs_new",
        "cs_old",
    ]
    assert body["entries"][1]["operations"][0]["id"] == "op_old"
    item_ids = {item["id"] for item in body["items"]}
    assert {show, season, episode} <= item_ids


def test_item_history_paginates_changesets(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="planned",
    )
    _insert_history_changeset(
        settings.db_path,
        library["library_id"],
        changeset_id="cs_a",
        created_at="2026-12-09T10:00:00.000Z",
        operations=[("op_a", show, "move", "/Show/a.mkv")],
    )
    _insert_history_changeset(
        settings.db_path,
        library["library_id"],
        changeset_id="cs_b",
        created_at="2026-12-10T10:00:00.000Z",
        operations=[("op_b", show, "move", "/Show/b.mkv")],
    )

    response = client.get(
        f"/api/items/{show}/history?page=2&page_size=1", headers=auth_headers
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert [entry["changeset"]["id"] for entry in body["entries"]] == ["cs_a"]


def test_clear_movie_cache_deletes_files_candidates_and_override(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    movie = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/电影 (2024).mkv",
        title="电影",
        year=2024,
        status="matched",
        match_provider="tmdb",
        match_id="1",
    )
    _insert_file(settings.db_path, movie, "/Movies/电影 (2024).mkv")
    _insert_candidate(settings.db_path, movie)
    fingerprint = override_fingerprint(
        library["library_id"], MediaType.MOVIE, "电影", 2024, 100
    )
    _insert_override(settings.db_path, library["library_id"], fingerprint)
    _execute(
        settings.db_path,
        "INSERT INTO provider_cache (id, provider, cache_kind, query_hash, payload_json, "
        "fetched_at, expires_at) VALUES ('pc_test', 'tmdb', 'search_movie', 'h', '{}', "
        "'2026-12-10T00:00:00.000Z', '2099-01-01T00:00:00.000Z')",
    )

    response = client.delete(f"/api/items/{movie}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 1}
    for table in ("media_items", "media_files", "candidates", "overrides"):
        assert _execute(settings.db_path, f"SELECT COUNT(*) FROM {table}")[0][0] == 0
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM provider_cache")[0][0] == 1


def test_clear_tv_cache_cascades_subtree_and_keeps_history_and_others(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="繁花",
        year=2023,
        status="matched",
        match_provider="tmdb",
        match_id="1",
    )
    season = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/Show/Season 01",
        parent_id=show,
        season=1,
        status="matched",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=season,
        season=1,
        episode=1,
        status="matched",
    )
    other = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Other",
        title="其他",
        year=2024,
        status="matched",
    )
    _insert_file(settings.db_path, episode, "/Show/Season 01/e01.mkv")
    _insert_candidate(settings.db_path, show)
    fingerprint = override_fingerprint(
        library["library_id"], MediaType.TV, "繁花", 2023, None
    )
    other_fingerprint = override_fingerprint(
        library["library_id"], MediaType.TV, "其他", 2024, None
    )
    _insert_override(settings.db_path, library["library_id"], fingerprint, "ovr_show")
    _insert_override(
        settings.db_path, library["library_id"], other_fingerprint, "ovr_other"
    )
    _insert_changeset(settings.db_path, library["library_id"])
    _execute(
        settings.db_path,
        "INSERT INTO change_ops (id, changeset_id, item_id, kind, role, source_path, "
        "target_path, payload_json, status, created_at, updated_at) VALUES "
        "('op_test', 'cs_action', ?, 'move', 'video', '/src.mkv', '/Show', '{}', "
        "'pending', '2026-12-10T00:00:00.000Z', '2026-12-10T00:00:00.000Z')",
        (show,),
    )
    _insert_run(
        settings.db_path,
        library["library_id"],
        scope_item_id=show,
        status="completed",
    )

    response = client.delete(f"/api/items/{show}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 3, "deleted_overrides": 1}
    remaining = _execute(settings.db_path, "SELECT id FROM media_items ORDER BY id")
    assert [row[0] for row in remaining] == [other]
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_files")[0][0] == 0
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM candidates")[0][0] == 0
    assert _execute(settings.db_path, "SELECT id FROM overrides ORDER BY id") == [
        ("ovr_other",)
    ]
    assert _execute(settings.db_path, "SELECT item_id FROM change_ops") == [(None,)]
    assert _execute(settings.db_path, "SELECT scope_item_id FROM runs") == [(None,)]


def test_clear_episode_cache_deletes_only_episode(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Show",
        title="剧集",
        status="matched",
    )
    season = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="season",
        path="/Show/Season 01",
        parent_id=show,
        season=1,
        status="matched",
    )
    episode = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        parent_id=season,
        season=1,
        episode=1,
        status="matched",
    )

    response = client.delete(f"/api/items/{episode}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 0}
    remaining = {
        row[0] for row in _execute(settings.db_path, "SELECT id FROM media_items")
    }
    assert remaining == {show, season}


def test_clear_item_cache_rejects_active_run_and_applying_changeset(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/movie.mkv",
        title="电影",
        status="matched",
    )
    _insert_run(settings.db_path, library["library_id"], status="queued")

    blocked_run = client.delete(f"/api/items/{item_id}/cache", headers=auth_headers)

    assert blocked_run.status_code == 409
    assert blocked_run.json()["code"] == "LIBRARY_BUSY"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1

    _execute(settings.db_path, "UPDATE runs SET status = 'completed'")
    _insert_changeset(settings.db_path, library["library_id"], status="applying")

    blocked_apply = client.delete(f"/api/items/{item_id}/cache", headers=auth_headers)

    assert blocked_apply.status_code == 409
    assert blocked_apply.json()["code"] == "LIBRARY_BUSY"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1


def test_clear_item_cache_requires_csrf_and_reports_missing(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    item_id = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/protected.mkv",
        title="电影",
        status="matched",
    )
    _insert_file(settings.db_path, item_id, "/Movies/protected.mkv")
    _insert_candidate(settings.db_path, item_id)

    no_csrf = client.delete(f"/api/items/{item_id}/cache")
    assert no_csrf.status_code == 403
    assert no_csrf.json()["code"] == "CSRF_INVALID"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_files")[0][0] == 1
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM candidates")[0][0] == 1

    missing = client.delete("/api/items/item_missing/cache", headers=auth_headers)
    assert missing.status_code == 404
    assert missing.json()["code"] == "NOT_FOUND"
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM media_items")[0][0] == 1


def test_clear_cache_requires_session(settings: Any) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        item_response = anonymous.delete("/api/items/item_x/cache")
        library_response = anonymous.delete("/api/libraries/lib_x/cache")

    assert item_response.status_code == 401
    assert library_response.status_code == 401


def test_clear_movie_cache_matches_override_by_video_size_bucket(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    movie = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="movie",
        path="/Movies/电影 (2024).mkv",
        title="电影",
        year=2024,
        status="matched",
    )
    _insert_file(settings.db_path, movie, "/Movies/电影 (2024).mkv")
    size = 150 * 1024 * 1024
    _execute(
        settings.db_path,
        "UPDATE media_files SET size = ? WHERE item_id = ?",
        (size, movie),
    )
    matching = override_fingerprint(
        library["library_id"], MediaType.MOVIE, "电影", 2024, size
    )
    other_bucket = override_fingerprint(
        library["library_id"], MediaType.MOVIE, "电影", 2024, 250 * 1024 * 1024
    )
    _insert_override(settings.db_path, library["library_id"], matching, "ovr_match")
    _insert_override(
        settings.db_path, library["library_id"], other_bucket, "ovr_other"
    )

    response = client.delete(f"/api/items/{movie}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 1}
    assert _execute(settings.db_path, "SELECT id FROM overrides") == [("ovr_other",)]


def test_clear_anime_cache_ignores_video_size_in_override_fingerprint(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    created = client.post(
        "/api/libraries",
        json={
            "name": "动漫库",
            "endpoint_id": library["endpoint_id"],
            "root_path": "/Anime",
            "media_type": "anime",
        },
        headers=auth_headers,
    )
    assert created.status_code == 201, created.text
    anime_library = str(created.json()["id"])
    show = _insert_item(
        settings.db_path,
        anime_library,
        kind="tv",
        path="/Anime/Show",
        title="番剧",
        year=2025,
        status="matched",
    )
    _insert_file(settings.db_path, show, "/Anime/Show/e01.mkv")
    _execute(
        settings.db_path,
        "UPDATE media_files SET size = ? WHERE item_id = ?",
        (150 * 1024 * 1024, show),
    )
    fingerprint = override_fingerprint(
        anime_library, MediaType.ANIME, "番剧", 2025, None
    )
    _insert_override(settings.db_path, anime_library, fingerprint, "ovr_anime")

    response = client.delete(f"/api/items/{show}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 1}
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM overrides")[0][0] == 0


def test_clear_item_cache_matches_override_by_metadata_titles(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/Blossoms",
        title=None,
        year=2023,
        metadata={"original_title": "Blossoms", "aliases": ["繁花别名"]},
        status="matched",
    )
    original_fp = override_fingerprint(
        library["library_id"], MediaType.TV, "Blossoms", 2023, None
    )
    alias_fp = override_fingerprint(
        library["library_id"], MediaType.TV, "繁花别名", 2023, None
    )
    _insert_override(settings.db_path, library["library_id"], original_fp, "ovr_orig")
    _insert_override(settings.db_path, library["library_id"], alias_fp, "ovr_alias")

    response = client.delete(f"/api/items/{show}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 2}
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM overrides")[0][0] == 0


def test_clear_item_cache_matches_override_by_path_basename(
    client: TestClient,
    auth_headers: dict[str, str],
    settings: Any,
    library: dict[str, str],
) -> None:
    show = _insert_item(
        settings.db_path,
        library["library_id"],
        kind="tv",
        path="/PathShow",
        title=None,
        year=2024,
        status="matched",
    )
    fingerprint = override_fingerprint(
        library["library_id"], MediaType.TV, "PathShow", 2024, None
    )
    _insert_override(settings.db_path, library["library_id"], fingerprint, "ovr_path")

    response = client.delete(f"/api/items/{show}/cache", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"deleted_items": 1, "deleted_overrides": 1}
    assert _execute(settings.db_path, "SELECT COUNT(*) FROM overrides")[0][0] == 0
