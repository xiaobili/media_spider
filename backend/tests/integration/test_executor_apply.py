import os
from pathlib import Path

import pytest
from app.adapters.local import LocalEndpoint
from app.db.models import (
    Backup,
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
)
from app.db.session import Database
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services.backup_service import BackupStore
from app.services.changeset_service import create_changeset, get_operations
from sqlalchemy import func, select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'executor.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes = b"video", mtime_ms: int = 1_700_000_000_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(database: Database, media: Path) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return library.id


async def add_movie(
    database: Database, library_id: str, *, name: str, file_path: str
) -> tuple[str, str]:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="movie",
            source_path=f"/{name}",
            parsed_title=name,
            year=2026,
            status="matched",
            metadata_json={"title": name, "year": 2026},
            confidence=90,
        )
        db.add(item)
        await db.flush()
        media_file = MediaFile(
            item_id=item.id,
            path=file_path,
            role="video",
            size=5,
            mtime_ms=1_700_000_000_000,
            last_seen_at="2026-01-01T00:00:00.000Z",
        )
        db.add(media_file)
        await db.commit()
        return item.id, media_file.id


async def make_executor(
    database: Database, library_id: str, backup_dir: Path
) -> ChangesetExecutor:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint = await db.get(Endpoint, library.endpoint_id)
        assert endpoint is not None
    adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
    return ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, backup_dir),
        WriteCoordinator(),
    )


async def plan(database: Database, library_id: str) -> str:
    async with database.session_factory() as db:
        changeset = await create_changeset(db, library_id=library_id)
        return changeset.id


async def test_apply_moves_file_and_updates_db(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    item_id, file_id = await add_movie(
        database, library_id, name="泥面人", file_path="/泥面人/old.mkv"
    )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    target = media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv"
    assert target.exists()
    assert not (media / "Movies" / "泥面人" / "old.mkv").exists()
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        item = await db.get(MediaItem, item_id)
        media_file = await db.get(MediaFile, file_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "applied"
    assert changeset.applied_at is not None
    assert item is not None and item.source_path == "/泥面人 (2026)"
    assert item.status == "applied"
    assert media_file is not None and media_file.path == "/泥面人 (2026)/泥面人 (2026).mkv"
    assert all(op.status == "applied" for op in operations)
    assert all(op.inverse_json for op in operations)
    mkdir_op = next(op for op in operations if op.kind == "mkdir")
    move_op = next(op for op in operations if op.kind == "move")
    assert mkdir_op.inverse_json["kind"] == "rmdir"
    assert move_op.inverse_json["kind"] == "move"


async def test_apply_is_idempotent_when_already_moved(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    _, file_id = await add_movie(
        database, library_id, name="泥面人", file_path="/泥面人/old.mkv"
    )
    changeset_id = await plan(database, library_id)

    target_dir = media / "Movies" / "泥面人 (2026)"
    target_dir.mkdir(parents=True)
    os.rename(media / "Movies" / "泥面人" / "old.mkv", target_dir / "泥面人 (2026).mkv")

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        media_file = await db.get(MediaFile, file_id)
    assert changeset is not None and changeset.status == "applied"
    assert media_file is not None and media_file.path == "/泥面人 (2026)/泥面人 (2026).mkv"


async def test_partial_failure_marks_partially_applied(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "Good" / "old.mkv")
    write(media / "Movies" / "Bad" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="Good", file_path="/Good/old.mkv")
    await add_movie(database, library_id, name="Bad", file_path="/Bad/old.mkv")
    changeset_id = await plan(database, library_id)
    (media / "Movies" / "Bad" / "old.mkv").unlink()

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    assert any(op.status == "failed" and op.error == "源文件不存在" for op in operations)
    assert (media / "Movies" / "Good (2026)" / "Good (2026).mkv").exists()


async def test_changed_source_fails_operation(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv", b"short")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")
    changeset_id = await plan(database, library_id)
    write(media / "Movies" / "泥面人" / "old.mkv", b"longer-content")

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    failed = [op for op in operations if op.status == "failed"]
    assert failed and failed[0].error == "源文件大小已变化"


async def test_write_text_overwrite_creates_backup(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "movie.nfo", b"old")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        db.add(
            ChangeOp(
                changeset_id=changeset.id,
                item_id=None,
                kind="write_text",
                role="nfo",
                source_path=None,
                target_path="/泥面人/movie.nfo",
                payload_json={"content": "<movie/>"},
                status="pending",
            )
        )
        await db.commit()
        changeset_id = changeset.id

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert (media / "Movies" / "泥面人" / "movie.nfo").read_bytes() == b"<movie/>"
    async with database.session_factory() as db:
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
        operations = await get_operations(db, changeset_id)
    assert backup_count == 1
    assert operations[0].inverse_json["kind"] == "restore_backup"
    assert operations[0].status == "applied"


async def test_recover_interrupted_changesets(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id, status="applying", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        apply_op = ChangeOp(
            changeset_id=changeset.id,
            kind="move",
            status="running",
            payload_json={"action": "apply"},
        )
        undo_op = ChangeOp(
            changeset_id=changeset.id,
            kind="move",
            status="running",
            payload_json={"action": "undo"},
        )
        db.add_all([apply_op, undo_op])
        await db.commit()
        changeset_id = changeset.id
        apply_op_id = apply_op.id
        undo_op_id = undo_op.id

    from app.services.changeset_service import recover_interrupted_changesets

    async with database.session_factory() as db:
        count = await recover_interrupted_changesets(db)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        apply_op = await db.get(ChangeOp, apply_op_id)
        undo_op = await db.get(ChangeOp, undo_op_id)
    assert count == 1
    assert changeset is not None and changeset.status == "partially_applied"
    assert apply_op is not None and apply_op.status == "pending"
    assert "action" not in apply_op.payload_json
    assert undo_op is not None and undo_op.status == "applied"
    assert undo_op.error == "撤销被中断，可重试"
