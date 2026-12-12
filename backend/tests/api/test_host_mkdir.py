from pathlib import Path

from app.core.config import Settings
from fastapi.testclient import TestClient


def test_mkdir_host_creates_directory(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    target = media_root / "新建文件夹"

    response = client.post(
        "/api/host/mkdir", json={"path": str(target)}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert Path(response.json()["path"]) == target.resolve()
    assert target.is_dir()


def test_mkdir_host_is_idempotent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    target = media_root / "Existing"
    target.mkdir()

    response = client.post(
        "/api/host/mkdir", json={"path": str(target)}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert Path(response.json()["path"]) == target.resolve()


def test_mkdir_host_allows_root_as_noop(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": "/"}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["path"] == "/"


def test_mkdir_host_requires_existing_parent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    response = client.post(
        "/api/host/mkdir",
        json={"path": str(media_root / "missing" / "child")},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_rejects_existing_file(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    (media_root / "note.txt").write_bytes(b"x")

    response = client.post(
        "/api/host/mkdir",
        json={"path": str(media_root / "note.txt")},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_rejects_relative_path(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": "relative/path"}, headers=auth_headers
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_returns_resolved_path_for_symlinked_parent(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    real = media_root / "real"
    real.mkdir()
    link = media_root / "link"
    link.symlink_to(real, target_is_directory=True)

    response = client.post(
        "/api/host/mkdir", json={"path": str(link / "child")}, headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["path"] == str((real / "child").resolve())
    assert (real / "child").is_dir()


def test_mkdir_host_rejects_symlink_loop(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    loop = media_root / "loop"
    loop.symlink_to(loop)

    response = client.post(
        "/api/host/mkdir", json={"path": str(loop / "child")}, headers=auth_headers
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_rejects_nul_byte(
    client: TestClient, auth_headers: dict[str, str], media_root: Path
) -> None:
    response = client.post(
        "/api/host/mkdir",
        json={"path": str(media_root / "bad\x00name")},
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_mkdir_host_requires_csrf(
    client: TestClient, media_root: Path
) -> None:
    response = client.post(
        "/api/host/mkdir", json={"path": str(media_root / "child")}
    )

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_mkdir_host_requires_session(settings: Settings) -> None:
    from app.main import create_app

    app = create_app(settings)
    with TestClient(app) as anonymous:
        response = anonymous.post("/api/host/mkdir", json={"path": "/tmp/x"})

    assert response.status_code == 401
