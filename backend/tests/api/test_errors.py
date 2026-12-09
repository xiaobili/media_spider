from typing import Any

import pytest
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.main import create_app
from fastapi import Query
from fastapi.testclient import TestClient


@pytest.fixture
def app(tmp_path):
    return create_app(Settings(data_dir=tmp_path, secret_key="test-secret", log_level="ERROR"))


def test_unknown_route_uses_error_envelope(app: Any) -> None:
    with TestClient(app) as client:
        response = client.get("/api/does-not-exist")

    assert response.status_code == 404
    body = response.json()
    assert body["code"] == "NOT_FOUND"
    assert body["detail"] is None
    assert body["request_id"].startswith("req_")
    assert body["request_id"] == response.headers["X-Request-ID"]


def test_app_error_is_rendered_with_detail(app: Any) -> None:
    def boom() -> None:
        raise AppError(
            "冲突了", code=ErrorCode.CONFLICT, detail={"status": "applied"}
        )

    app.add_api_route("/api/_boom", boom, methods=["GET"])

    with TestClient(app) as client:
        response = client.get("/api/_boom")

    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"
    assert response.json()["message"] == "冲突了"
    assert response.json()["detail"] == {"status": "applied"}


def test_validation_error_is_rendered(app: Any) -> None:
    def validate(n: int = Query(...)) -> dict[str, int]:
        return {"n": n}

    app.add_api_route("/api/_validate", validate, methods=["GET"])

    with TestClient(app) as client:
        response = client.get("/api/_validate", params={"n": "abc"})

    assert response.status_code == 422
    body = response.json()
    assert body["code"] == "VALIDATION_ERROR"
    assert isinstance(body["detail"], dict)
    assert body["detail"]["errors"]
    assert body["request_id"].startswith("req_")
