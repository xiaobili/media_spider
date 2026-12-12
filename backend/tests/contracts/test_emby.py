"""Emby client and post-apply refresh tests (M4 Task 5)."""

import logging
from pathlib import Path

import httpx
import pytest
import respx
from app.adapters.emby import EmbyClient
from app.core.crypto import SecretCipher
from app.core.secrets import set_secret_key
from app.db.models import Setting
from app.db.session import Database
from app.services import emby_service

BASE = "http://emby.local:8096"
API_KEY = "abcd1234"


@pytest.fixture(autouse=True)
def _secret() -> None:
    set_secret_key("emby-test-secret")
    yield
    set_secret_key(None)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'emby.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def seed_config(
    database: Database,
    *,
    base_url: str | None = BASE,
    api_key: str | None = API_KEY,
    mappings: list[dict] | None = None,
) -> None:
    value = {
        "base_url": base_url,
        "api_key_enc": SecretCipher("emby-test-secret").encrypt(api_key)
        if api_key
        else None,
        "library_mappings": mappings or [],
    }
    async with database.session_factory() as db:
        db.add(Setting(key=emby_service.SETTING_KEY, value_json=value))
        await db.commit()


@respx.mock
async def test_refresh_item_uses_token_header_and_item_route() -> None:
    route = respx.post(f"{BASE}/Items/item_1/Refresh").mock(
        return_value=httpx.Response(204)
    )
    client = EmbyClient(BASE, API_KEY)
    try:
        await client.refresh_item("item_1")
    finally:
        await client.aclose()

    assert route.called
    assert (
        route.calls[0].request.headers["Authorization"]
        == f'MediaBrowser Token="{API_KEY}"'
    )
    assert route.calls[0].request.headers["X-Emby-Token"] == API_KEY


@respx.mock
async def test_refresh_library_uses_library_route() -> None:
    route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )
    client = EmbyClient(BASE, API_KEY)
    try:
        await client.refresh_library()
    finally:
        await client.aclose()

    assert route.called
    assert (
        route.calls[0].request.headers["Authorization"]
        == f'MediaBrowser Token="{API_KEY}"'
    )
    assert route.calls[0].request.headers["X-Emby-Token"] == API_KEY


@respx.mock
async def test_refresh_prefers_targeted_item_mapping(database: Database) -> None:
    await seed_config(
        database,
        mappings=[
            {
                "library_id": "lib_1",
                "emby_library": "Movies",
                "emby_item_id": "item_9",
            }
        ],
    )
    item_route = respx.post(f"{BASE}/Items/item_9/Refresh").mock(
        return_value=httpx.Response(204)
    )
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(database, "lib_1")

    assert item_route.called
    assert not library_route.called


@respx.mock
async def test_refresh_falls_back_to_full_library(database: Database) -> None:
    await seed_config(database)
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(database, "lib_1")

    assert library_route.called


@respx.mock
async def test_refresh_failure_only_logs_warning(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    await seed_config(database)
    respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(500, text="boom")
    )

    with caplog.at_level(logging.WARNING, logger="app.services.emby_service"):
        await emby_service.refresh_after_apply(database, "lib_1")

    assert any("emby" in record.message.lower() for record in caplog.records)


@respx.mock
async def test_unconfigured_emby_makes_no_request(database: Database) -> None:
    await seed_config(database, base_url=None, api_key=None)
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(database, "lib_1")

    assert not library_route.called
