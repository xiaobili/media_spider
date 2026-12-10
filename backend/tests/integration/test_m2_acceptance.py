import os
from pathlib import Path

import pytest
from app.db.models import ChangeSet, Endpoint, Library, MediaFile, MediaItem, Run
from app.db.session import Database
from app.services import changeset_service
from app.services.scan_service import ScanService
from sqlalchemy import select

from tests.integration.execution_helpers import make_executor


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'm2.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes, mtime_ms: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def scan_tv(database: Database, media: Path) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        run = Run(library_id=library.id, status="running", scan_mode="incremental")
        db.add(run)
        await db.commit()
        await ScanService(db).execute(run, library, endpoint)
        return library.id, endpoint.id


async def test_m2_acceptance(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(
        media / "TV" / "Show" / "Season 01" / "e01.mkv",
        b"episode-1",
        1_700_000_000_001,
    )
    write(
        media / "TV" / "Show" / "Season 01" / "e01.srt",
        b"subtitle",
        1_700_000_000_002,
    )
    write(
        media / "TV" / "Show" / "Season 01" / "e02.mkv",
        b"episode-2",
        1_700_000_000_003,
    )
    library_id, _ = await scan_tv(database, media)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        changeset_id = changeset.id
        operations = await changeset_service.get_operations(db, changeset_id)
        subtitle_op = next(op for op in operations if op.role == "subtitle")

        # Review step: toggle an operation off and back on.
        disabled = await changeset_service.update_operation(
            db,
            changeset_id=changeset_id,
            operation_id=subtitle_op.id,
            enabled=False,
        )
        assert disabled.status == "skipped"
        enabled = await changeset_service.update_operation(
            db,
            changeset_id=changeset_id,
            operation_id=subtitle_op.id,
            enabled=True,
        )
        assert enabled.status == "pending"

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    season = media / "TV" / "Show" / "Season 01"
    assert (season / "Show - S01E01.mkv").exists()
    assert (season / "Show - S01E01.srt").exists()
    assert (season / "Show - S01E02.mkv").exists()
    assert not (season / "e01.mkv").exists()

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        episodes = list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library_id,
                    MediaItem.kind == "episode",
                )
            )
        )
        files = list(
            await db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(MediaItem.library_id == library_id)
            )
        )
        operations = await changeset_service.get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "applied"
    assert {episode.source_path for episode in episodes} == {
        "/Show/Season 01/Show - S01E01.mkv",
        "/Show/Season 01/Show - S01E02.mkv",
    }
    assert all(episode.status == "applied" for episode in episodes)
    assert any(file.path.endswith("Show - S01E01.srt") for file in files)
    assert all(op.applied_at is not None and op.inverse_json for op in operations)

    await executor.undo(changeset_id)

    assert (season / "e01.mkv").exists()
    assert (season / "e01.srt").exists()
    assert not (season / "Show - S01E01.mkv").exists()
    async with database.session_factory() as db:
        restored = await db.get(ChangeSet, changeset_id)
        restored_ops = await changeset_service.get_operations(db, changeset_id)
    assert restored is not None and restored.status == "undone"
    assert all(op.status == "pending" for op in restored_ops)
    assert all(op.applied_at is None and op.inverse_json is None for op in restored_ops)

    # Partial failure: one source disappears between plan and apply.
    async with database.session_factory() as db:
        second = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        second_id = second.id
    (season / "e02.mkv").unlink()
    await executor.apply(second_id)

    async with database.session_factory() as db:
        partial = await db.get(ChangeSet, second_id)
        partial_ops = await changeset_service.get_operations(db, second_id)
    assert partial is not None and partial.status in {
        "partially_applied",
        "failed",
    }
    assert any(op.status == "failed" for op in partial_ops)
    assert (season / "Show - S01E01.mkv").exists()

    await executor.undo(second_id)

    assert (season / "e01.mkv").exists()
    assert not (season / "Show - S01E01.mkv").exists()
    async with database.session_factory() as db:
        after_undo = await db.get(ChangeSet, second_id)
    assert after_undo is not None and after_undo.status == "partially_applied"
