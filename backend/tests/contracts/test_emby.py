"""Emby client and post-apply refresh tests (M4 Task 5)."""

import json
import logging
from pathlib import Path

import httpx
import pytest
import respx
from app.adapters.emby import EmbyClient
from app.core.crypto import SecretCipher
from app.core.secrets import set_secret_key
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, Setting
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
    path_mappings: list[dict] | None = None,
) -> None:
    value = {
        "base_url": base_url,
        "api_key_enc": SecretCipher("emby-test-secret").encrypt(api_key)
        if api_key
        else None,
        "library_mappings": mappings or [],
        "path_mappings": path_mappings or [],
    }
    async with database.session_factory() as db:
        db.add(Setting(key=emby_service.SETTING_KEY, value_json=value))
        await db.commit()


async def seed_apply_context(
    database: Database, tmp_path: Path, ops: list[dict]
) -> tuple[str, str, Path]:
    """Seed a local library, an applied changeset and its operations."""
    media = tmp_path / "media"
    media.mkdir(parents=True, exist_ok=True)
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url=str(media), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
        )
        db.add(library)
        await db.flush()
        changeset = ChangeSet(
            library_id=library.id, status="applied", policy="review_all"
        )
        db.add(changeset)
        await db.flush()
        context = {"endpoint_id": endpoint.id, "root_path": "/Movies"}
        for op in ops:
            payload = {"source": context, "target": context}
            payload.update(op.get("payload", {}))
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    kind=op["kind"],
                    status="applied",
                    role=op.get("role"),
                    source_path=op.get("source_path"),
                    target_path=op["target_path"],
                    payload_json=payload,
                )
            )
        await db.commit()
        return library.id, changeset.id, media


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
    request = route.calls[0].request
    assert request.headers["Authorization"] == f'MediaBrowser Token="{API_KEY}"'
    assert request.headers["X-Emby-Token"] == API_KEY
    # ``None`` modes (the API default) do not refresh metadata or images.
    assert request.url.params["metadataRefreshMode"] == "Default"
    assert request.url.params["imageRefreshMode"] == "Default"
    # Matches the web UI's "scan new and updated files" action.
    assert request.url.params["Recursive"] == "true"
    assert request.url.params["replaceAllMetadata"] == "false"
    assert request.url.params["replaceAllImages"] == "false"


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
    request = item_route.calls[0].request
    assert request.url.params["metadataRefreshMode"] == "Default"
    assert request.url.params["imageRefreshMode"] == "Default"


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


@respx.mock
async def test_apply_reports_changed_paths_instead_of_full_scan(
    database: Database, tmp_path: Path
) -> None:
    library_id, changeset_id, media = await seed_apply_context(
        database,
        tmp_path,
        [
            {
                "kind": "rename",
                "source_path": "/A/old.mkv",
                "target_path": "/A (2020)/A (2020).mkv",
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/A (2020)/movie.nfo",
            },
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A (2020)/folder.jpg",
            },
            {"kind": "mkdir", "target_path": "/A (2020)"},
        ],
    )
    await seed_config(database)
    updated_route = respx.post(f"{BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(204)
    )
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(
        database, library_id, changeset_id=changeset_id
    )

    assert updated_route.called
    assert not library_route.called
    body = json.loads(updated_route.calls[0].request.content)
    updates = {item["Path"]: item["UpdateType"] for item in body["Updates"]}
    assert updates == {
        str(media / "Movies/A/old.mkv"): "Deleted",
        str(media / "Movies/A (2020)/A (2020).mkv"): "Created",
        str(media / "Movies/A (2020)/movie.nfo"): "Modified",
        str(media / "Movies/A (2020)/folder.jpg"): "Modified",
    }


@respx.mock
async def test_apply_refreshes_library_scanning_new_and_modified_files(
    database: Database, tmp_path: Path
) -> None:
    """The mapped library gets the UI's "scan new and updated files" refresh.

    That request queues immediately, unlike ``/Library/Media/Updated`` which
    waits for Jellyfin's ``LibraryMonitorDelay`` (60s by default).
    """
    library_id, changeset_id, _media = await seed_apply_context(
        database,
        tmp_path,
        [{"kind": "write_text", "target_path": "/A (2020)/movie.nfo"}],
    )
    await seed_config(
        database,
        mappings=[
            {
                "library_id": library_id,
                "emby_library": "Movies",
                "emby_item_id": "item_9",
            }
        ],
    )
    item_route = respx.post(f"{BASE}/Items/item_9/Refresh").mock(
        return_value=httpx.Response(204)
    )
    updated_route = respx.post(f"{BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(204)
    )
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(
        database, library_id, changeset_id=changeset_id
    )

    assert item_route.called
    params = item_route.calls[0].request.url.params
    assert params["metadataRefreshMode"] == "Default"
    assert params["imageRefreshMode"] == "Default"
    assert params["Recursive"] == "true"
    assert params["replaceAllMetadata"] == "false"
    assert params["replaceAllImages"] == "false"
    assert not updated_route.called
    assert not library_route.called


@respx.mock
async def test_apply_reports_paths_through_configured_prefix_mapping(
    database: Database, tmp_path: Path
) -> None:
    library_id, changeset_id, media = await seed_apply_context(
        database,
        tmp_path,
        [{"kind": "write_text", "target_path": "/A (2020)/movie.nfo"}],
    )
    await seed_config(
        database,
        path_mappings=[
            {"source_prefix": str(media), "target_prefix": "/jellyfin/media"}
        ],
    )
    updated_route = respx.post(f"{BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(
        database, library_id, changeset_id=changeset_id
    )

    body = json.loads(updated_route.calls[0].request.content)
    assert body["Updates"] == [
        {
            "Path": "/jellyfin/media/Movies/A (2020)/movie.nfo",
            "UpdateType": "Modified",
        }
    ]


@respx.mock
async def test_remote_only_changes_fall_back_to_library_refresh(
    database: Database, tmp_path: Path
) -> None:
    library_id, changeset_id, _media = await seed_apply_context(
        database, tmp_path, []
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        remote = Endpoint(
            name="openlist",
            kind="openlist",
            base_url="http://openlist.local",
            root_path="/",
        )
        db.add(remote)
        await db.flush()
        db.add(
            ChangeOp(
                changeset_id=changeset_id,
                kind="write_text",
                status="applied",
                target_path="/A (2020)/movie.nfo",
                payload_json={
                    "source": {
                        "endpoint_id": library.endpoint_id,
                        "root_path": library.root_path,
                    },
                    "target": {"endpoint_id": remote.id, "root_path": "/Movies"},
                },
            )
        )
        await db.commit()
    await seed_config(database)
    updated_route = respx.post(f"{BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(204)
    )
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(
        database, library_id, changeset_id=changeset_id
    )

    # Jellyfin cannot see OpenList logical paths, so report nothing.
    assert not updated_route.called
    assert library_route.called


@respx.mock
async def test_empty_updates_resolve_library_item_id_by_name(
    database: Database,
) -> None:
    await seed_config(
        database,
        mappings=[
            {
                "library_id": "lib_1",
                "emby_library": "Movies",
                "emby_item_id": None,
            }
        ],
    )
    folders_route = respx.get(f"{BASE}/Library/VirtualFolders").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"Name": "Shows", "ItemId": "item_tv", "Locations": ["/tv"]},
                # Jellyfin may serialize either casing; handle both.
                {"name": "Movies", "itemId": "item_movies", "locations": ["/media"]},
            ],
        )
    )
    item_route = respx.post(f"{BASE}/Items/item_movies/Refresh").mock(
        return_value=httpx.Response(204)
    )
    library_route = respx.post(f"{BASE}/Library/Refresh").mock(
        return_value=httpx.Response(204)
    )

    await emby_service.refresh_after_apply(database, "lib_1")

    assert folders_route.called
    assert item_route.called
    assert not library_route.called
