from pathlib import Path
from typing import Any

import httpx
import respx
from app.core.config import Settings
from fastapi.testclient import TestClient


def _create_endpoint(
    client: TestClient,
    headers: dict[str, str],
    media_root: Path,
    *,
    root_path: str = "/",
) -> dict[str, Any]:
    response = client.post(
        "/api/endpoints",
        json={
            "name": "本地媒体",
            "kind": "local",
            "base_url": str(media_root),
            "root_path": root_path,
        },
        headers=headers,
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_browse_endpoint_scope_is_relative_to_endpoint_root(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "Movies" / "Inception").mkdir(parents=True)
    (media_root / "Movies" / "poster.jpg").write_bytes(b"x")
    endpoint = _create_endpoint(client, auth_headers, media_root, root_path="/Movies")

    listing = client.get(
        f"/api/endpoints/{endpoint['id']}/browse", params={"path": "/"}
    )

    assert listing.status_code == 200
    payload = listing.json()
    assert payload["path"] == "/"
    assert payload["parent"] is None
    assert [entry["name"] for entry in payload["entries"]] == ["Inception"]
    assert payload["entries"][0]["path"] == "/Inception"

    nested = client.get(
        f"/api/endpoints/{endpoint['id']}/browse", params={"path": "/Inception"}
    ).json()
    assert nested["path"] == "/Inception"
    assert nested["parent"] == "/"
    assert nested["entries"] == []


def test_browse_storage_scope_ignores_endpoint_root(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "Movies").mkdir()
    (media_root / "Anime").mkdir()
    endpoint = _create_endpoint(client, auth_headers, media_root, root_path="/Movies")

    listing = client.get(
        f"/api/endpoints/{endpoint['id']}/browse",
        params={"path": "/", "scope": "storage"},
    )

    assert listing.status_code == 200
    assert [entry["name"] for entry in listing.json()["entries"]] == ["Anime", "Movies"]


def test_browse_rejects_paths_outside_scope(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    endpoint = _create_endpoint(client, auth_headers, media_root, root_path="/Movies")

    response = client.get(
        f"/api/endpoints/{endpoint['id']}/browse", params={"path": "/../etc"}
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_browse_draft_local_endpoint(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "Library").mkdir()
    (media_root / "note.txt").write_bytes(b"x")

    response = client.post(
        "/api/endpoints/browse",
        json={"kind": "local", "base_url": str(media_root), "path": "/"},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert [entry["name"] for entry in response.json()["entries"]] == ["Library"]
    assert response.json()["entries"][0]["path"] == "/Library"


def test_browse_draft_requires_csrf(
    client: TestClient, media_root: Path
) -> None:
    response = client.post(
        "/api/endpoints/browse",
        json={"kind": "local", "base_url": str(media_root), "path": "/"},
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


@respx.mock
def test_browse_draft_openlist_lists_directories(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    route = respx.post("http://openlist.local/api/fs/list").mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 200,
                "message": "",
                "data": {
                    "content": [
                        {"name": "QUARK", "is_dir": True},
                        {"name": "movie.mkv", "is_dir": False},
                        {"name": "音乐", "is_dir": True},
                    ],
                    "total": 3,
                },
            },
        )
    )

    response = client.post(
        "/api/endpoints/browse",
        json={
            "kind": "openlist",
            "base_url": "http://openlist.local",
            "credentials": {"token": "openlist-token"},
            "path": "/",
        },
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert [entry["name"] for entry in response.json()["entries"]] == ["QUARK", "音乐"]
    assert route.calls[0].request.headers["Authorization"] == "openlist-token"


def test_browse_host_directories(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "Movies").mkdir()
    (media_root / "Anime").mkdir()
    (media_root / "poster.jpg").write_bytes(b"x")

    response = client.get("/api/host/browse", params={"path": str(media_root)})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["path"] == str(media_root.resolve())
    assert payload["parent"] == str(media_root.resolve().parent)
    assert [entry["name"] for entry in payload["entries"]] == ["Anime", "Movies"]
    assert payload["entries"][0]["path"] == str(media_root.resolve() / "Anime")


def test_browse_host_requires_absolute_path(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.get("/api/host/browse", params={"path": "relative/path"})

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_browse_requires_session(settings: Settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.get("/api/host/browse")

    assert response.status_code == 401
