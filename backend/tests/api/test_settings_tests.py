import httpx
import respx
from fastapi.testclient import TestClient

EMBY = "http://emby.local:8096"
WEBHOOK = "https://hook.local/events"


def _configure_emby(client: TestClient, headers: dict[str, str]) -> None:
    response = client.put(
        "/api/settings/emby",
        json={"base_url": EMBY, "api_key": "abcd1234"},
        headers=headers,
    )
    assert response.status_code == 200, response.text


def _configure_webhook(client: TestClient, headers: dict[str, str]) -> None:
    response = client.put(
        "/api/settings/notifications",
        json={"webhook_url": WEBHOOK, "enabled": True},
        headers=headers,
    )
    assert response.status_code == 200, response.text


@respx.mock
def test_emby_test_reports_success(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    _configure_emby(client, auth_headers)
    route = respx.get(f"{EMBY}/System/Info").mock(
        return_value=httpx.Response(200, json={"ServerName": "emby"})
    )

    response = client.post("/api/settings/emby/test", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert route.called
    assert (
        route.calls[0].request.headers["Authorization"]
        == 'MediaBrowser Token="abcd1234"'
    )
    assert route.calls[0].request.headers["X-Emby-Token"] == "abcd1234"


@respx.mock
def test_emby_test_reports_remote_failure(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    _configure_emby(client, auth_headers)
    respx.get(f"{EMBY}/System/Info").mock(return_value=httpx.Response(500))

    response = client.post("/api/settings/emby/test", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False
    assert response.json()["message"]


def test_emby_test_without_config_is_not_ok(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post("/api/settings/emby/test", headers=auth_headers)

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False


@respx.mock
def test_notification_test_posts_event(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    _configure_webhook(client, auth_headers)
    route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))

    response = client.post(
        "/api/settings/notifications/test", headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is True
    assert route.called
    assert b"notification.test" in route.calls[0].request.content


def test_notification_test_without_config_is_not_ok(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.post(
        "/api/settings/notifications/test", headers=auth_headers
    )

    assert response.status_code == 200, response.text
    assert response.json()["ok"] is False


def test_settings_tests_require_csrf(client: TestClient) -> None:
    emby = client.post("/api/settings/emby/test")
    notification = client.post("/api/settings/notifications/test")

    assert emby.status_code == 403
    assert notification.status_code == 403
