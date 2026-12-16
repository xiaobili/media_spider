from pathlib import Path

import pytest
from app.core.time import utc_now_iso
from app.db.models import (
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
    SessionRow,
    User,
)
from app.db.session import Database
from sqlalchemy import func, inspect, select
from sqlalchemy.exc import IntegrityError

EXPECTED_TABLES = {
    "users",
    "sessions",
    "endpoints",
    "naming_templates",
    "libraries",
    "provider_configs",
    "provider_cache",
    "media_items",
    "media_files",
    "candidates",
    "runs",
    "run_logs",
    "change_sets",
    "change_ops",
    "target_artifacts",
    "overrides",
    "settings",
    "backups",
}


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def _seed_user(database: Database) -> User:
    async with database.session_factory() as session:
        user = User(username="admin", password_hash="hash")
        session.add(user)
        await session.commit()
        return user


async def test_all_design_tables_are_created(database: Database) -> None:
    async with database.engine.connect() as connection:
        tables = await connection.run_sync(lambda sync: set(inspect(sync).get_table_names()))

    assert tables == EXPECTED_TABLES


async def test_foreign_keys_are_enforced(database: Database) -> None:
    async with database.session_factory() as session:
        session.add(
            SessionRow(
                id="hashed-token-1",
                user_id="usr_missing",
                csrf_token="csrf",
                created_at=utc_now_iso(),
                last_seen_at=utc_now_iso(),
                expires_at=utc_now_iso(),
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_user_delete_cascades_sessions(database: Database) -> None:
    user = await _seed_user(database)
    async with database.session_factory() as session:
        session.add(
            SessionRow(
                id="hashed-token-2",
                user_id=user.id,
                csrf_token="csrf",
                created_at=utc_now_iso(),
                last_seen_at=utc_now_iso(),
                expires_at=utc_now_iso(),
            )
        )
        await session.commit()

    async with database.session_factory() as session:
        stored = await session.get(User, user.id)
        assert stored is not None
        await session.delete(stored)
        await session.commit()

    async with database.session_factory() as session:
        count = await session.scalar(select(func.count()).select_from(SessionRow))

    assert count == 0


async def _seed_library(database: Database) -> Library:
    async with database.session_factory() as session:
        endpoint = Endpoint(name="local", kind="local", base_url="/media", root_path="/")
        session.add(endpoint)
        await session.flush()
        library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
        )
        session.add(library)
        await session.commit()
        return library


async def test_partial_unique_index_allows_one_missing_duplicate(database: Database) -> None:
    library = await _seed_library(database)

    async with database.session_factory() as session:
        session.add(
            MediaItem(
                library_id=library.id,
                kind="movie",
                source_path="/Movie",
                status="matched",
            )
        )
        session.add(
            MediaItem(
                library_id=library.id,
                kind="movie",
                source_path="/Movie",
                status="missing",
            )
        )
        await session.commit()

    async with database.session_factory() as session:
        session.add(
            MediaItem(
                library_id=library.id,
                kind="movie",
                source_path="/Movie",
                status="parsed",
            )
        )
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_json_columns_roundtrip(database: Database) -> None:
    library = await _seed_library(database)

    async with database.session_factory() as session:
        item = MediaItem(
            library_id=library.id,
            kind="movie",
            source_path="/Movie",
            status="matched",
            metadata_json={"title": "繁花", "genres": ["剧情"]},
        )
        session.add(item)
        await session.commit()
        item_id = item.id

    async with database.session_factory() as session:
        stored = await session.get(MediaItem, item_id)

    assert stored is not None
    assert stored.metadata_json == {"title": "繁花", "genres": ["剧情"]}


async def test_media_file_unique_per_item(database: Database) -> None:
    library = await _seed_library(database)
    async with database.session_factory() as session:
        item = MediaItem(
            library_id=library.id,
            kind="movie",
            source_path="/Movie",
            status="parsed",
        )
        session.add(item)
        await session.flush()
        session.add(MediaFile(item_id=item.id, path="/Movie/a.mkv", role="video"))
        session.add(MediaFile(item_id=item.id, path="/Movie/a.mkv", role="video"))
        with pytest.raises(IntegrityError):
            await session.commit()


async def test_defaults_and_ids(database: Database) -> None:
    user = await _seed_user(database)

    assert user.id.startswith("usr_")
    assert user.created_at.endswith("Z")
    assert user.updated_at.endswith("Z")
