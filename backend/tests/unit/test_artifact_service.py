from pathlib import Path

import pytest
from app.db.session import Database
from app.domain.target import TargetContext, TargetKey
from app.services.artifact_service import (
    delete_artifact,
    load_artifacts,
    move_artifact,
    record_artifact,
)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'artifacts.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def test_record_load_and_move(database: Database) -> None:
    key = TargetKey.build(TargetContext("ep1", "/TV"), "/A/a.nfo")
    target = TargetKey.build(TargetContext("ep1", "/TV"), "/B/a.nfo")
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=key,
            content_sha256="h1",
            source_url=None,
            size=10,
            mtime_ms=100,
            op_id="op1",
            changeset_id="cs1",
        )
        await db.commit()
        assert (await load_artifacts(db, [key]))[key].last_op_id == "op1"
        await move_artifact(db, key, target)
        await db.commit()
        assert key not in await load_artifacts(db, [key])
        assert (await load_artifacts(db, [target]))[target].path == "/B/a.nfo"


async def test_record_upserts_same_primary_key(database: Database) -> None:
    key = TargetKey.build(TargetContext("ep1", "/TV"), "/A/a.nfo")
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=key,
            content_sha256="h1",
            source_url="https://example/a",
            size=1,
            mtime_ms=10,
            op_id="op1",
            changeset_id="cs1",
        )
        await record_artifact(
            db,
            key=key,
            content_sha256="h2",
            source_url=None,
            size=2,
            mtime_ms=20,
            op_id="op2",
            changeset_id="cs2",
        )
        await db.commit()

        rows = await load_artifacts(db, [key])
        assert list(rows) == [key]
        artifact = rows[key]
        assert artifact.content_sha256 == "h2"
        assert artifact.source_url is None
        assert artifact.size == 2
        assert artifact.mtime_ms == 20
        assert artifact.last_op_id == "op2"
        assert artifact.last_changeset_id == "cs2"


async def test_load_empty_keys_returns_empty_mapping(database: Database) -> None:
    async with database.session_factory() as db:
        assert await load_artifacts(db, []) == {}


async def test_load_batches_multiple_keys(database: Database) -> None:
    first = TargetKey("ep1", "/TV", "/A/a.nfo")
    second = TargetKey("ep2", "/Movies", "/B/b.nfo")
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=first,
            content_sha256="h1",
            source_url=None,
            size=1,
            mtime_ms=1,
            op_id="op1",
            changeset_id="cs1",
        )
        await record_artifact(
            db,
            key=second,
            content_sha256="h2",
            source_url=None,
            size=2,
            mtime_ms=2,
            op_id="op2",
            changeset_id="cs1",
        )
        await db.commit()
        loaded = await load_artifacts(db, [first, second])
        assert set(loaded) == {first, second}


async def test_delete_artifact_removes_record(database: Database) -> None:
    key = TargetKey.build(TargetContext("ep1", "/TV"), "/A/a.nfo")
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=key,
            content_sha256="h1",
            source_url=None,
            size=10,
            mtime_ms=100,
            op_id="op1",
            changeset_id="cs1",
        )
        await delete_artifact(db, key)
        await db.commit()
        assert await load_artifacts(db, [key]) == {}


async def test_move_missing_source_is_noop(database: Database) -> None:
    missing = TargetKey("ep1", "/TV", "/A/missing.nfo")
    target = TargetKey("ep1", "/TV", "/B/missing.nfo")
    async with database.session_factory() as db:
        await move_artifact(db, missing, target)
        await db.commit()
        assert await load_artifacts(db, [target]) == {}


async def test_move_overwrites_existing_target(database: Database) -> None:
    source = TargetKey("ep1", "/TV", "/A/a.nfo")
    target = TargetKey("ep1", "/TV", "/B/a.nfo")
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=source,
            content_sha256="new",
            source_url=None,
            size=20,
            mtime_ms=200,
            op_id="op2",
            changeset_id="cs2",
        )
        await record_artifact(
            db,
            key=target,
            content_sha256="old",
            source_url=None,
            size=10,
            mtime_ms=100,
            op_id="op1",
            changeset_id="cs1",
        )
        await move_artifact(db, source, target)
        await db.commit()
        rows = await load_artifacts(db, [source, target])
        assert source not in rows
        assert rows[target].content_sha256 == "new"
        assert rows[target].last_op_id == "op2"
