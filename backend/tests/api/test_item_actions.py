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
