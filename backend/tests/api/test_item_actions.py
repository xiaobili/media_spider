import sqlite3
from typing import Any

from fastapi.testclient import TestClient

from tests.api.test_items import _insert_item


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
