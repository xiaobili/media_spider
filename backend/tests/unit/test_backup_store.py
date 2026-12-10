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
