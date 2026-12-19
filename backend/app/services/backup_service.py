"""File backups for overwrite operations (applied before destructive writes)."""

import asyncio
from pathlib import Path

from sqlalchemy import select

from app.core.ids import new_id
from app.core.time import utc_now_iso
from app.db.models import Backup
from app.db.session import Database


class BackupStore:
    def __init__(self, database: Database, backup_dir: Path) -> None:
        self.database = database
        self.backup_dir = backup_dir

    async def create(
        self, *, op_id: str | None, original_path: str, data: bytes
    ) -> Backup:
        backup_id = new_id("bak_")
        backup_path = self.backup_dir / f"{backup_id}.bin"
        await asyncio.to_thread(self._write_backup_file, backup_path, data)
        backup = Backup(
            id=backup_id,
            op_id=op_id,
            original_path=original_path,
            backup_path=str(backup_path),
            size=len(data),
            created_at=utc_now_iso(),
        )
        async with self.database.session_factory() as db:
            db.add(backup)
            await db.commit()
        return backup

    async def get(self, backup_id: str) -> Backup | None:
        async with self.database.session_factory() as db:
            return await db.get(Backup, backup_id)

    @staticmethod
    def _write_backup_file(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    async def cleanup_orphans(self) -> int:
        """Delete ``bak_*.bin`` files with no corresponding backup row."""
        if not self.backup_dir.exists():
            return 0
        async with self.database.session_factory() as db:
            known = set((await db.execute(select(Backup.id))).scalars().all())
        removed = 0
        for path in self.backup_dir.glob("bak_*.bin"):
            if not path.is_file() or path.stem in known:
                continue
            try:
                path.unlink()
            except FileNotFoundError:
                continue
            removed += 1
        return removed
