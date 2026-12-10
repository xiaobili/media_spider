import os
from pathlib import Path

from app.adapters.local import LocalEndpoint
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services.backup_service import BackupStore
from app.services.changeset_service import create_changeset


def write(path: Path, content: bytes = b"video", mtime_ms: int = 1_700_000_000_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(database: Database, media: Path, *, media_type: str = "movie") -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"ep-{media_type}",
            kind="local",
            base_url=str(media),
            root_path="/",
        )
        db.add(endpoint)
        await db.flush()
        root = "/Movies" if media_type == "movie" else "/TV"
        library = Library(
            name=f"lib-{media_type}",
            endpoint_id=endpoint.id,
            root_path=root,
            media_type=media_type,
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return library.id


async def add_video_item(
    database: Database,
    library_id: str,
    *,
    kind: str,
    name: str,
    item_path: str,
    file_path: str,
    parent_id: str | None = None,
    season: int | None = None,
    episode: int | None = None,
) -> tuple[str, str]:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            parent_id=parent_id,
            kind=kind,
            source_path=item_path,
            parsed_title=name,
            year=2026,
            season=season,
            episode_start=episode,
            episode_end=episode,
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
