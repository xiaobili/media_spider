"""Notification settings API tests (M6 Task 5)."""

from fastapi.testclient import TestClient


def test_put_notifications_roundtrip(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/notifications",
        json={"webhook_url": "https://hook.local/events", "enabled": True},
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert response.json() == {
        "webhook_url": "https://hook.local/events",
        "enabled": True,
        "configured": True,
    }
    settings = client.get("/api/settings").json()["notifications"]
    assert settings["configured"] is True

    disabled = client.put(
        "/api/settings/notifications",
        json={"enabled": False},
        headers=auth_headers,
    )
    assert disabled.json()["webhook_url"] == "https://hook.local/events"
    assert disabled.json()["configured"] is False

    cleared = client.put(
        "/api/settings/notifications",
        json={"webhook_url": None},
        headers=auth_headers,
    )
    assert cleared.json() == {
        "webhook_url": None,
        "enabled": False,
        "configured": False,
    }


def test_invalid_webhook_url_is_rejected(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/notifications",
        json={"webhook_url": "ftp://hook.local"},
        headers=auth_headers,
    )
    assert response.status_code == 422


def test_notifications_require_csrf(client: TestClient) -> None:
    response = client.put(
        "/api/settings/notifications", json={"enabled": True}
    )
    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"
