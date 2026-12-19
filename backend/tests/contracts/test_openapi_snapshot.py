import json
from pathlib import Path

from app.core.config import Settings
from app.main import create_app

SNAPSHOT = Path(__file__).parent / "openapi.json"


def test_openapi_snapshot_matches(tmp_path: Path) -> None:
    app = create_app(
        Settings(data_dir=tmp_path, secret_key="snapshot-secret", log_level="ERROR")
    )
    current = json.loads(json.dumps(app.openapi(), ensure_ascii=False, sort_keys=True))
    expected = json.loads(SNAPSHOT.read_text(encoding="utf-8"))

    assert current == expected, "OpenAPI 漂移，请更新 tests/contracts/openapi.json"


def test_expected_routes_exist(tmp_path: Path) -> None:
    app = create_app(
        Settings(data_dir=tmp_path, secret_key="snapshot-secret", log_level="ERROR")
    )
    paths = set(app.openapi()["paths"])

    assert {
        "/api/auth/setup",
        "/api/auth/login",
        "/api/auth/me",
        "/api/endpoints",
        "/api/endpoints/{endpoint_id}",
        "/api/libraries",
        "/api/libraries/{library_id}",
        "/api/libraries/{library_id}/runs",
        "/api/libraries/{library_id}/cache",
        "/api/runs",
        "/api/runs/{run_id}",
        "/api/runs/{run_id}/events",
        "/api/runs/{run_id}/cancel",
        "/api/items",
        "/api/items/{item_id}",
        "/api/items/{item_id}/search",
        "/api/items/{item_id}/scan",
        "/api/items/{item_id}/match",
        "/api/items/{item_id}/ignore",
        "/api/items/{item_id}/restore",
        "/api/items/{item_id}/rescrape",
        "/api/items/{item_id}/cache",
        "/api/items/{item_id}/apply",
        "/api/items/{item_id}/undo",
        "/api/items/{item_id}/rename",
        "/api/items/{item_id}/history",
        "/api/settings/providers",
        "/api/settings/emby/test",
        "/api/settings/notifications/test",
        "/api/health",
    } <= paths
