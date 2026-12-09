import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings
from app.core.rate_limit import SlidingWindowLimiter
from app.core.time import to_iso, utc_now
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path, secret_key="test-secret", log_level="ERROR")


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def _setup(client: TestClient, username: str = "admin", password: str = "pw") -> dict[str, Any]:
    response = client.post(
        "/api/auth/setup", json={"username": username, "password": password}
    )
    assert response.status_code == 201, response.text
    return response.json()


def _rewrite_session(settings: Settings, column: str, value: str) -> None:
    connection = sqlite3.connect(settings.db_path)
    try:
        connection.execute(f"UPDATE sessions SET {column} = ?", (value,))
        connection.commit()
    finally:
        connection.close()


def test_setup_creates_admin_session_and_cookie(client: TestClient) -> None:
    body = _setup(client)

    assert body["user"]["id"].startswith("usr_")
    assert body["csrf_token"].startswith("csrf_")
    assert client.cookies.get("ms_session")

    response = client.get("/api/auth/me")
    assert response.status_code == 200
    assert response.json()["needs_setup"] is False
    assert response.json()["user"]["username"] == "admin"


def test_setup_sets_http_only_cookie(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/setup", json={"username": "admin", "password": "pw"}
        )

    cookie = response.headers["set-cookie"].lower()
    assert "ms_session=" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "path=/" in cookie
    assert "secure" not in cookie


def test_setup_is_disabled_after_first_admin(client: TestClient) -> None:
    _setup(client)

    response = client.post(
        "/api/auth/setup", json={"username": "other", "password": "pw"}
    )

    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"


def test_login_logout_flow(client: TestClient) -> None:
    setup_body = _setup(client)
    csrf_token = setup_body["csrf_token"]

    logout = client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_token})
    assert logout.status_code == 204
    assert client.get("/api/auth/me").status_code == 401

    login = client.post("/api/auth/login", json={"username": "admin", "password": "pw"})
    assert login.status_code == 200
    assert login.json()["csrf_token"].startswith("csrf_")
    assert client.get("/api/auth/me").status_code == 200


def test_logout_rejects_missing_or_wrong_csrf(client: TestClient) -> None:
    body = _setup(client)

    missing = client.post("/api/auth/logout")
    wrong = client.post("/api/auth/logout", headers={"X-CSRF-Token": "wrong"})

    assert missing.status_code == 403
    assert missing.json()["code"] == "CSRF_INVALID"
    assert wrong.status_code == 403
    assert wrong.json()["code"] == "CSRF_INVALID"
    assert body["csrf_token"] != "wrong"


def test_login_rejects_wrong_password(client: TestClient) -> None:
    _setup(client)

    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": "wrong"}
    )

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_login_is_rate_limited(client: TestClient) -> None:
    _setup(client)

    for _ in range(5):
        response = client.post(
            "/api/auth/login", json={"username": "admin", "password": "wrong"}
        )
        assert response.status_code == 401

    blocked = client.post(
        "/api/auth/login", json={"username": "admin", "password": "pw"}
    )

    assert blocked.status_code == 429
    assert blocked.json()["code"] == "RATE_LIMITED"


def test_me_requires_session(settings: Settings) -> None:
    app = create_app(settings)
    with TestClient(app) as client:
        response = client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.json()["code"] == "UNAUTHORIZED"


def test_idle_session_expires(client: TestClient, settings: Settings) -> None:
    _setup(client)
    _rewrite_session(settings, "last_seen_at", to_iso(utc_now() - timedelta(hours=25)))

    response = client.get("/api/auth/me")

    assert response.status_code == 401


def test_absolute_session_expiry(client: TestClient, settings: Settings) -> None:
    _setup(client)
    _rewrite_session(settings, "expires_at", to_iso(utc_now() - timedelta(hours=1)))

    response = client.get("/api/auth/me")

    assert response.status_code == 401


def test_secure_cookie_over_https(tmp_path: Path) -> None:
    app = create_app(Settings(data_dir=tmp_path, secret_key="test-secret"))
    with TestClient(app, base_url="https://testserver") as client:
        response = client.post(
            "/api/auth/setup", json={"username": "admin", "password": "pw"}
        )

    assert "secure" in response.headers["set-cookie"].lower()


def test_admin_bootstrap_from_settings(tmp_path: Path) -> None:
    app = create_app(
        Settings(
            data_dir=tmp_path,
            secret_key="test-secret",
            admin_user="boss",
            admin_password="boot-pass",
        )
    )
    with TestClient(app) as client:
        health = client.get("/api/health")
        login = client.post(
            "/api/auth/login", json={"username": "boss", "password": "boot-pass"}
        )

    assert health.json()["needs_setup"] is False
    assert login.status_code == 200


def test_sliding_window_limiter() -> None:
    limiter = SlidingWindowLimiter(limit=2, window_seconds=60)

    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is True
    assert limiter.allow("ip") is False

    limiter.reset("ip")
    assert limiter.allow("ip") is True
