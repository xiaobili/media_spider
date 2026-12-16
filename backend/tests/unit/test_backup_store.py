import asyncio
from pathlib import Path

import pytest
from app.db.session import Database
from app.services.backup_service import BackupStore


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'backup.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def test_backup_writes_file_and_row(
    database: Database, tmp_path: Path
) -> None:
    store = BackupStore(database, tmp_path / "backups")
    payload = b"<movie />"

    backup = await store.create(
        op_id=None, original_path="/Movies/x/movie.nfo", data=payload
    )

    assert backup.id.startswith("bak_")
    assert backup.size == len(payload)
    content = await asyncio.to_thread(Path(backup.backup_path).read_bytes)
    assert content == payload
    assert Path(backup.backup_path).parent == tmp_path / "backups"

    loaded = await store.get(backup.id)
    assert loaded is not None
    assert loaded.original_path == "/Movies/x/movie.nfo"


async def test_cleanup_orphans_removes_only_unknown_backup_files(
    database: Database, tmp_path: Path
) -> None:
    backup_dir = tmp_path / "backups"
    store = BackupStore(database, backup_dir)
    kept = await store.create(
        op_id=None, original_path="/Movies/x/movie.nfo", data=b"keep"
    )
    orphan = backup_dir / "bak_orphan.bin"
    orphan.write_bytes(b"orphan")
    unrelated = backup_dir / "notes.txt"
    unrelated.write_bytes(b"not a backup")

    removed = await store.cleanup_orphans()

    assert removed == 1
    assert await asyncio.to_thread(Path(kept.backup_path).exists)
    assert not await asyncio.to_thread(orphan.exists)
    assert await asyncio.to_thread(unrelated.exists)


async def test_cleanup_orphans_handles_missing_directory(
    database: Database, tmp_path: Path
) -> None:
    store = BackupStore(database, tmp_path / "does-not-exist")

    assert await store.cleanup_orphans() == 0
