from typing import Any

from fastapi.testclient import TestClient


def _templates(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/api/settings")
    assert response.status_code == 200, response.text
    return response.json()["templates"]


def test_settings_exposes_defaults(client: TestClient) -> None:
    response = client.get("/api/settings")

    assert response.status_code == 200
    body = response.json()
    assert body["general"]["log_level"] == "error"
    assert body["general"]["cleanup"]["log_retention_runs"] == 100
    assert [provider["provider"] for provider in body["providers"]] == [
        "tmdb",
        "bangumi",
    ]
    assert all(
        provider["credentials_configured"] is False
        for provider in body["providers"]
    )
    assert body["emby"] == {
        "base_url": None,
        "api_key_configured": False,
        "api_key_masked": None,
        "library_mappings": [],
        "path_mappings": [],
    }
    templates = body["templates"]
    assert len(templates) == 3
    assert {template["media_type"] for template in templates} == {
        "movie",
        "tv",
        "anime",
    }
    assert all(template["is_default"] for template in templates)


def test_default_seeding_is_idempotent(client: TestClient) -> None:
    first = _templates(client)
    second = _templates(client)

    assert [item["id"] for item in first] == [item["id"] for item in second]


def test_update_default_template(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    templates = _templates(client)
    movie = next(item for item in templates if item["media_type"] == "movie")
    custom = "{{ title }}/{{ title }} - custom{{ ext }}"

    response = client.put(
        "/api/settings/templates",
        json=[
            {
                "id": movie["id"],
                "name": "自定义电影",
                "media_type": "movie",
                "template": custom,
                "is_default": True,
            }
        ],
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    updated = response.json()
    movie_defaults = [
        item
        for item in updated
        if item["media_type"] == "movie" and item["is_default"]
    ]
    assert len(movie_defaults) == 1
    assert movie_defaults[0]["id"] == movie["id"]
    assert movie_defaults[0]["template"] == custom

    current = _templates(client)
    assert len([item for item in current if item["media_type"] == "movie"]) == 1
    assert next(
        item for item in current if item["id"] == movie["id"]
    )["template"] == custom


def test_create_custom_non_default_template(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/templates",
        json=[
            {
                "name": "剧集备选",
                "media_type": "tv",
                "template": "{{ title }}/{{ title }} S{{ episode }}{{ ext }}",
                "is_default": False,
            }
        ],
        headers=auth_headers,
    )

    assert response.status_code == 200, response.text
    assert len(response.json()) == 4
    tv_defaults = [
        item
        for item in response.json()
        if item["media_type"] == "tv" and item["is_default"]
    ]
    assert len(tv_defaults) == 1


def test_invalid_template_is_rejected(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.put(
        "/api/settings/templates",
        json=[
            {
                "name": "坏模板",
                "media_type": "movie",
                "template": "{{ title ",
                "is_default": False,
            }
        ],
        headers=auth_headers,
    )

    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"


def test_delete_custom_template(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    created = client.put(
        "/api/settings/templates",
        json=[
            {
                "name": "待删除模板",
                "media_type": "tv",
                "template": "{{ title }}/{{ title }} S{{ episode }}{{ ext }}",
                "is_default": False,
            }
        ],
        headers=auth_headers,
    )
    assert created.status_code == 200, created.text
    template = next(
        item for item in created.json() if item["name"] == "待删除模板"
    )

    response = client.delete(
        f"/api/settings/templates/{template['id']}", headers=auth_headers
    )

    assert response.status_code == 204, response.text
    assert all(item["id"] != template["id"] for item in _templates(client))


def test_delete_default_template_promotes_another(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    created = client.put(
        "/api/settings/templates",
        json=[
            {
                "name": "剧集备选",
                "media_type": "tv",
                "template": "{{ title }}/{{ title }} S{{ episode }}{{ ext }}",
                "is_default": False,
            }
        ],
        headers=auth_headers,
    )
    assert created.status_code == 200, created.text
    tv_default = next(
        item
        for item in _templates(client)
        if item["media_type"] == "tv" and item["is_default"]
    )

    response = client.delete(
        f"/api/settings/templates/{tv_default['id']}", headers=auth_headers
    )

    assert response.status_code == 204, response.text
    tv_templates = [item for item in _templates(client) if item["media_type"] == "tv"]
    assert len(tv_templates) == 1
    assert tv_templates[0]["name"] == "剧集备选"
    assert tv_templates[0]["is_default"] is True


def test_delete_last_template_of_media_type_is_rejected(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    movie = next(
        item for item in _templates(client) if item["media_type"] == "movie"
    )

    response = client.delete(
        f"/api/settings/templates/{movie['id']}", headers=auth_headers
    )

    assert response.status_code == 409
    assert response.json()["code"] == "CONFLICT"
    assert any(item["id"] == movie["id"] for item in _templates(client))


def test_delete_missing_template_returns_not_found(
    client: TestClient, auth_headers: dict[str, str]
) -> None:
    response = client.delete("/api/settings/templates/tpl_missing", headers=auth_headers)

    assert response.status_code == 404


def test_templates_require_csrf(client: TestClient) -> None:
    response = client.put("/api/settings/templates", json=[])

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"


def test_delete_template_requires_csrf(client: TestClient) -> None:
    template = _templates(client)[0]

    response = client.delete(f"/api/settings/templates/{template['id']}")

    assert response.status_code == 403
    assert response.json()["code"] == "CSRF_INVALID"
