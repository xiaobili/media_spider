import os
from pathlib import Path

import pytest
from app.db.models import ChangeOp, ChangeSet, MediaFile, MediaItem
from app.db.session import Database
from app.services.changeset_service import get_operations

from tests.integration.execution_helpers import (
    add_video_item,
    make_executor,
    plan,
    seed,
    write,
)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'undo.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def raw_changeset(
    database: Database, library_id: str, operations: list[dict]
) -> str:
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        for operation in operations:
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    item_id=None,
                    kind=operation["kind"],
                    role=operation.get("role"),
                    source_path=operation.get("source_path"),
                    target_path=operation["target_path"],
                    payload_json=operation.get("payload", {}),
                    status="pending",
                )
            )
        await db.commit()
        return changeset.id


async def test_apply_then_undo_restores_files_and_db(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    item_id, file_id = await add_video_item(
        database,
        library_id,
        kind="movie",
        name="泥面人",
        item_path="/泥面人",
        file_path="/泥面人/old.mkv",
    )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    await executor.undo(changeset_id)

    assert (media / "Movies" / "泥面人" / "old.mkv").exists()
    assert not (media / "Movies" / "泥面人 (2026)").exists()
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        item = await db.get(MediaItem, item_id)
        media_file = await db.get(MediaFile, file_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert changeset.undone_at is not None
    assert item is not None and item.source_path == "/泥面人" and item.status == "matched"
    assert media_file is not None and media_file.path == "/泥面人/old.mkv"
    assert all(op.status == "pending" for op in operations)
    assert all(op.inverse_json is None and op.applied_at is None for op in operations)


async def test_undo_is_idempotent_when_already_restored(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    await add_video_item(
        database,
        library_id,
        kind="movie",
        name="泥面人",
        item_path="/泥面人",
        file_path="/泥面人/old.mkv",
    )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    target_dir = media / "Movies" / "泥面人 (2026)"
    os.rename(target_dir / "泥面人 (2026).mkv", media / "Movies" / "泥面人" / "old.mkv")
    await executor.undo(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert (media / "Movies" / "泥面人" / "old.mkv").exists()


async def test_partial_undo_marks_partially_applied(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    for name in ("Good", "Bad"):
        write(media / "Movies" / name / "old.mkv")
    library_id = await seed(database, media)
    for name in ("Good", "Bad"):
        await add_video_item(
            database,
            library_id,
            kind="movie",
            name=name,
            item_path=f"/{name}",
            file_path=f"/{name}/old.mkv",
        )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    (media / "Movies" / "Bad (2026)" / "Bad (2026).mkv").unlink()
    await executor.undo(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    assert (media / "Movies" / "Good" / "old.mkv").exists()
    failed_undo = [op for op in operations if op.status == "applied" and op.error]
    assert failed_undo and "撤销失败" in failed_undo[0].error


async def test_undo_restores_write_text_backup(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "movie.nfo", b"old")
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/泥面人/movie.nfo",
                "payload": {"content": "<movie/>"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    assert (media / "Movies" / "泥面人" / "movie.nfo").read_bytes() == b"<movie/>"

    await executor.undo(changeset_id)

    assert (media / "Movies" / "泥面人" / "movie.nfo").read_bytes() == b"old"
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert operations[0].status == "pending"


async def test_undo_deletes_newly_written_file(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/泥面人/movie.nfo",
                "payload": {"content": "<movie/>"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    assert (media / "Movies" / "泥面人" / "movie.nfo").exists()

    await executor.undo(changeset_id)

    assert not (media / "Movies" / "泥面人" / "movie.nfo").exists()


async def test_undo_reports_non_empty_directory(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    await add_video_item(
        database,
        library_id,
        kind="movie",
        name="泥面人",
        item_path="/泥面人",
        file_path="/泥面人/old.mkv",
    )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    (media / "Movies" / "泥面人 (2026)" / "keep.txt").write_text("x", encoding="utf-8")
    await executor.undo(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    mkdir_op = next(op for op in operations if op.kind == "mkdir")
    assert mkdir_op.status == "applied"
    assert mkdir_op.error and "撤销失败" in mkdir_op.error
    assert (media / "Movies" / "泥面人 (2026)" / "keep.txt").exists()
