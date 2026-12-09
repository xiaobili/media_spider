import pytest
from app.core.config import Settings
from app.main import create_app
from fastapi.testclient import TestClient


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(data_dir=tmp_path, secret_key="test-secret", log_level="ERROR")


@pytest.fixture
def client(settings: Settings) -> TestClient:
    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


def test_health_reports_ready_state(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "status": "ok",
        "version": "0.1.0",
        "db": "ok",
        "migrations": "current",
        "worker": "idle",
        "needs_setup": True,
    }


def test_health_has_request_id_header(client: TestClient) -> None:
    response = client.get("/api/health")

    assert response.headers["X-Request-ID"].startswith("req_")
