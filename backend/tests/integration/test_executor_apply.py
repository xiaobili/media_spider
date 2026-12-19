import asyncio
import hashlib
import os
from pathlib import Path

import httpx
import pytest
import respx
from app.adapters.local import LocalEndpoint
from app.db.models import (
    Backup,
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
    NamingTemplate,
    TargetArtifact,
)
from app.db.session import Database
from app.domain.changeset import (
    DeleteInverse,
    MoveInverse,
    NoneInverse,
    RestoreBackupInverse,
    TargetLocation,
    parse_inverse,
)
from app.domain.digests import canonical_text_digest
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services.backup_service import BackupStore
from app.services.changeset_service import create_changeset, get_operations
from sqlalchemy import func, select, text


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


class CountingLocalEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.capabilities_calls = 0

    async def capabilities(self, refresh: bool = False):
        self.capabilities_calls += 1
        return await super().capabilities(refresh)


class SlowLocalEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.active = 0
        self.max_active = 0

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)
            await super().write_text(target, content, overwrite=overwrite)
        finally:
            self.active -= 1


class SlowMkdirEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.active = 0
        self.max_active = 0
        self.parent_missing: list[str] = []

    async def mkdir(self, path: str) -> None:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        fs_path = self._fs_path(path)
        # "/Movies/d1" is depth one and its parent may itself be new.
        if path.count("/") > 2 and not fs_path.parent.exists():
            self.parent_missing.append(path)
        try:
            await asyncio.sleep(0.05)
            await super().mkdir(path)
        finally:
            self.active -= 1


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


async def library_context(
    database: Database, library_id: str
) -> tuple[dict[str, str], str]:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        return (
            {
                "endpoint_id": library.endpoint_id,
                "root_path": library.root_path,
            },
            library.endpoint_id,
        )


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
                    item_id=operation.get("item_id"),
                    kind=operation["kind"],
                    role=operation.get("role"),
                    source_path=operation.get("source_path"),
                    target_path=operation["target_path"],
                    payload_json=operation.get("payload", {}),
                    status=operation.get("status", "pending"),
                    error=operation.get("error"),
                )
            )
        await db.commit()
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

    target = media / "Movies" / "泥面人" / "movie.nfo"
    assert target.read_bytes() == b"<movie/>"
    async with database.session_factory() as db:
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
        operations = await get_operations(db, changeset_id)
        backup_rows = list(await db.scalars(select(Backup)))
        library = await db.get(Library, library_id)
        assert library is not None
        artifact = await db.get(
            TargetArtifact,
            (library.endpoint_id, "/Movies", "/泥面人/movie.nfo"),
        )
    assert backup_count == 1
    assert operations[0].inverse_json["kind"] == "restore_backup"
    assert operations[0].status == "applied"
    assert operations[0].payload_json["written_size"] == len(b"<movie/>")
    assert isinstance(operations[0].payload_json["written_mtime_ms"], int)
    inverse = parse_inverse(operations[0].inverse_json)
    assert isinstance(inverse, RestoreBackupInverse)
    assert inverse.target.path == "/泥面人/movie.nfo"
    assert inverse.target.root_path == "/Movies"
    assert (
        await asyncio.to_thread(Path(backup_rows[0].backup_path).read_bytes)
        == b"old"
    )
    assert inverse.backup_sha256 == hashlib.sha256(b"old").hexdigest()
    assert operations[0].content_sha256 == canonical_text_digest("<movie/>")
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest("<movie/>")
    assert artifact.size == len(b"<movie/>")
    assert artifact.mtime_ms == operations[0].payload_json["written_mtime_ms"]


async def test_apply_fetches_capabilities_once_per_endpoint(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, library.endpoint_id)  # type: ignore[union-attr]
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        for index in range(3):
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    item_id=None,
                    kind="write_text",
                    role="nfo",
                    target_path=f"/泥面人/{index}.nfo",
                    payload_json={"content": "<movie/>"},
                    status="pending",
                )
            )
        await db.commit()
        changeset_id = changeset.id
    assert library is not None and endpoint is not None

    adapter = CountingLocalEndpoint(
        endpoint.id, endpoint.base_url or "", endpoint.root_path
    )
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, tmp_path / "backups"),
        WriteCoordinator(),
    )
    await executor.apply(changeset_id)

    assert adapter.capabilities_calls == 1


async def test_apply_honors_library_write_concurrency_above_endpoint_default(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.write_concurrency = 8
        endpoint = await db.get(Endpoint, library.endpoint_id)
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        for index in range(8):
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    item_id=None,
                    kind="write_text",
                    role="nfo",
                    target_path=f"/并发/{index}.nfo",
                    payload_json={"content": "<movie/>"},
                    status="pending",
                )
            )
        await db.commit()
        changeset_id = changeset.id
    assert endpoint is not None

    adapter = SlowLocalEndpoint(
        endpoint.id, endpoint.base_url or "", endpoint.root_path
    )
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, tmp_path / "backups"),
        WriteCoordinator(),
    )
    await executor.apply(changeset_id)

    # The endpoint hard cap is 16 and the library asks for 8; the old fixed
    # endpoint default of 4 must not silently clamp the library setting.
    assert 5 <= adapter.max_active <= 8


async def test_apply_creates_mkdir_layers_concurrently(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.write_concurrency = 4
        endpoint = await db.get(Endpoint, library.endpoint_id)
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        for target in ("/d1", "/d1/a", "/d1/b", "/d1/a/x", "/d1/b/y"):
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    item_id=None,
                    kind="mkdir",
                    role=None,
                    target_path=target,
                    payload_json={},
                    status="pending",
                )
            )
        await db.commit()
        changeset_id = changeset.id
    assert endpoint is not None

    adapter = SlowMkdirEndpoint(
        endpoint.id, endpoint.base_url or "", endpoint.root_path
    )
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, tmp_path / "backups"),
        WriteCoordinator(),
    )
    await executor.apply(changeset_id)

    # Siblings in one depth layer overlap; no child starts before its parent.
    assert adapter.max_active >= 2
    assert adapter.parent_missing == []
    for target in ("d1", "d1/a", "d1/b", "d1/a/x", "d1/b/y"):
        assert (media / "Movies" / target).is_dir()


async def seed_tv(database: Database, media: Path, template: str) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local-tv", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        naming = NamingTemplate(name="flat", media_type="tv", template=template)
        db.add(naming)
        await db.flush()
        library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
            naming_template_id=naming.id,
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return library.id


async def add_show(
    database: Database, library_id: str, *, name: str, video_path: str
) -> tuple[str, str, str]:
    """Seed a tv / season / episode tree plus the episode's video file."""
    async with database.session_factory() as db:
        top = MediaItem(
            library_id=library_id,
            kind="tv",
            source_path=f"/{name}",
            parsed_title=name,
            status="matched",
            metadata_json={"title": name},
            confidence=90,
        )
        db.add(top)
        await db.flush()
        season = MediaItem(
            library_id=library_id,
            parent_id=top.id,
            kind="season",
            source_path=f"/{name}/Season 01",
            season=1,
            status="matched",
        )
        db.add(season)
        await db.flush()
        episode = MediaItem(
            library_id=library_id,
            parent_id=season.id,
            kind="episode",
            source_path=video_path,
            season=1,
            episode_start=1,
            episode_end=1,
            status="matched",
            confidence=90,
        )
        db.add(episode)
        await db.flush()
        db.add(
            MediaFile(
                item_id=episode.id,
                path=video_path,
                role="video",
                size=5,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()
        return top.id, season.id, episode.id


async def test_apply_flat_template_updates_paths_without_unique_conflict(
    database: Database, tmp_path: Path
) -> None:
    """A template without a season directory must not collide with the show path.

    Seasons have no directory of their own in a flat layout, so writing the
    episode's parent directory onto the season item would duplicate the tv
    item's ``source_path`` and violate the unique index.
    """
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "old.mkv")
    template = (
        '{{ title }}/{{ title }} - S{{ "%02d"|format(season) }}'
        'E{{ "%02d"|format(episode) }}{{ ext }}'
    )
    library_id = await seed_tv(database, media, template)
    _, season_id, episode_id = await add_show(
        database,
        library_id,
        name="Show",
        video_path="/Show/Season 01/old.mkv",
    )
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    target = media / "TV" / "Show" / "Show - S01E01.mkv"
    assert target.exists()
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        season = await db.get(MediaItem, season_id)
        episode = await db.get(MediaItem, episode_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "applied"
    assert all(op.status == "applied" for op in operations)
    assert episode is not None and episode.source_path == "/Show/Show - S01E01.mkv"
    # The season keeps its old directory until the next scan reconciles the
    # flat hierarchy; it must not steal the show's path.
    assert season is not None and season.source_path == "/Show/Season 01"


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


async def test_apply_waits_out_another_writer_holding_the_lock(
    tmp_path: Path,
) -> None:
    """Apply must retry its short writes while another task holds the writer lock.

    SQLite has a single writer. A scan batch or another apply can keep the lock
    slightly longer than this connection's ``busy_timeout``; the operation
    bookkeeping write must be retried instead of failing the change set with
    "database is locked".
    """
    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'busy.db'}", busy_timeout_ms=50
    )
    await database.create_all()
    release = asyncio.Event()
    try:
        media = tmp_path / "media"
        write(media / "Movies" / "泥面人" / "old.mkv")
        library_id = await seed(database, media)
        await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")
        changeset_id = await plan(database, library_id)
        executor = await make_executor(database, library_id, tmp_path / "backups")

        lock_held = asyncio.Event()

        async def hold_lock() -> None:
            async with database.session_factory() as blocker:
                await blocker.execute(text("UPDATE libraries SET name = name"))
                lock_held.set()
                await release.wait()
                await blocker.commit()

        blocker = asyncio.create_task(hold_lock())
        await asyncio.wait_for(lock_held.wait(), timeout=5)
        try:
            apply_task = asyncio.create_task(executor.apply(changeset_id))
            await asyncio.sleep(0.2)
            release.set()
            await asyncio.wait_for(apply_task, timeout=10)
        finally:
            release.set()
        await asyncio.wait_for(blocker, timeout=5)

        async with database.session_factory() as db:
            operations = await get_operations(db, changeset_id)
        assert all(op.status == "applied" for op in operations)
    finally:
        await database.dispose()


async def test_claim_failure_marks_only_that_operation_failed(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A busy error while claiming one operation must not abort the change set."""
    from sqlalchemy.exc import OperationalError

    media = tmp_path / "media"
    write(media / "Movies" / "Good" / "old.mkv")
    write(media / "Movies" / "Bad" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="Good", file_path="/Good/old.mkv")
    await add_movie(database, library_id, name="Bad", file_path="/Bad/old.mkv")
    changeset_id = await plan(database, library_id)
    executor = await make_executor(database, library_id, tmp_path / "backups")

    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    failing_id = next(op.id for op in operations if op.target_path and "/Bad" in op.target_path)
    original = executor._claim_apply

    async def claim(operation_id: str):
        if operation_id == failing_id:
            raise OperationalError(
                "UPDATE change_ops",
                {},
                Exception("database is locked"),
            )
        return await original(operation_id)

    monkeypatch.setattr(executor, "_claim_apply", claim)

    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    failed = [op for op in operations if op.id == failing_id]
    assert len(failed) == 1
    assert failed[0].status == "failed"
    assert "database is locked" in (failed[0].error or "")
    assert any(op.status == "applied" for op in operations)


async def test_write_text_dateadded_only_change_is_skipped(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    existing = (
        '<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n'
        "<movie><title>泥面人</title><dateadded>2026-01-01 00:00:00</dateadded></movie>"
    )
    desired = existing.replace("2026-01-01 00:00:00", "2026-12-14 12:00:00")
    write(media / "Movies" / "泥面人" / "movie.nfo", existing.encode("utf-8"))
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
                payload_json={"content": desired},
                status="pending",
            )
        )
        await db.commit()
        changeset_id = changeset.id

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert (
        media / "Movies" / "泥面人" / "movie.nfo"
    ).read_bytes() == existing.encode("utf-8")
    async with database.session_factory() as db:
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
        operations = await get_operations(db, changeset_id)
        library = await db.get(Library, library_id)
        assert library is not None
        artifact = await db.get(
            TargetArtifact,
            (library.endpoint_id, "/Movies", "/泥面人/movie.nfo"),
        )
    assert backup_count == 0
    assert operations[0].status == "applied"
    assert operations[0].inverse_json["kind"] == "none"
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest(desired)
    assert artifact.last_op_id == operations[0].id
    assert artifact.size == len(existing.encode("utf-8"))
    assert artifact.mtime_ms == 1_700_000_000_000


async def test_apply_records_artifact_with_content_digest_and_stat(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    (media / "Movies" / "Show" / "Season 01").mkdir(parents=True)
    content = '<?xml version="1.0"?><movie><title>x</title></movie>'
    target_path = "/Show/Season 01/x.nfo"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": target_path,
                "payload": {
                    "target": context,
                    "content": content,
                    "content_sha256": canonical_text_digest(content),
                },
            }
        ],
    )
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
    op_id = operation.id

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        artifact = await db.get(
            TargetArtifact, (endpoint_id, "/Movies", target_path)
        )
        stored_op = await db.get(ChangeOp, op_id)
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest(content)
    assert artifact.last_op_id == op_id
    assert artifact.last_changeset_id == changeset_id
    assert artifact.source_url is None
    assert artifact.size == len(content.encode("utf-8"))
    assert artifact.mtime_ms is not None
    assert stored_op is not None
    assert stored_op.status == "applied"
    assert stored_op.content_sha256 == canonical_text_digest(content)
    inverse = parse_inverse(stored_op.inverse_json)
    assert isinstance(inverse, DeleteInverse)
    assert inverse.target == TargetLocation(
        endpoint_id=endpoint_id,
        root_path="/Movies",
        path=target_path,
    )
    assert inverse.size == artifact.size
    assert inverse.mtime_ms == artifact.mtime_ms


async def test_write_text_new_file_records_delete_inverse_from_post_write_stat(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    (media / "Movies" / "泥面人").mkdir(parents=True)
    content = "<movie/>"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/泥面人/new.nfo",
                "payload": {
                    "target": context,
                    "content": content,
                    "content_sha256": canonical_text_digest(content),
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    target = media / "Movies" / "泥面人" / "new.nfo"
    stat = target.stat()
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
    inverse = parse_inverse(operation.inverse_json)
    assert isinstance(inverse, DeleteInverse)
    assert inverse.target == TargetLocation(
        endpoint_id=endpoint_id, root_path="/Movies", path="/泥面人/new.nfo"
    )
    assert inverse.size == len(content.encode("utf-8"))
    assert inverse.mtime_ms == stat.st_mtime_ns // 1_000_000
    assert operation.content_sha256 == canonical_text_digest(content)


async def test_upload_existing_same_size_different_content_is_overwritten(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"BBBB")
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    source = tmp_path / "downloads" / "poster.jpg"
    write(source, b"AAAA")
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {
                    "target": context,
                    "local_path": str(source),
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert target.read_bytes() == b"AAAA"
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        artifact = await db.get(
            TargetArtifact, (endpoint_id, "/Movies", "/A/poster.jpg")
        )
        backups = list(await db.scalars(select(Backup)))
    assert operation.status == "applied"
    inverse = parse_inverse(operation.inverse_json)
    assert isinstance(inverse, RestoreBackupInverse)
    assert inverse.target == TargetLocation(
        endpoint_id=endpoint_id, root_path="/Movies", path="/A/poster.jpg"
    )
    assert len(backups) == 1
    backup_bytes = await asyncio.to_thread(
        Path(backups[0].backup_path).read_bytes
    )
    assert backup_bytes == b"BBBB"
    assert inverse.backup_sha256 == hashlib.sha256(backup_bytes).hexdigest()
    assert operation.content_sha256 == hashlib.sha256(b"AAAA").hexdigest()
    assert artifact is not None
    assert artifact.content_sha256 == hashlib.sha256(b"AAAA").hexdigest()
    assert artifact.source_url is None
    assert artifact.size == 4
    assert artifact.last_op_id == operation.id


async def test_upload_download_failure_leaves_target_unchanged(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"original")
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    poster_url = "https://image.tmdb.org/t/p/original/fails.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {"target": context, "source_url": poster_url},
            }
        ],
    )
    monkeypatch.setattr("app.pipeline.executor.IMAGE_DOWNLOAD_ATTEMPTS", 1)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    with respx.mock:
        respx.get(poster_url).mock(return_value=httpx.Response(500))
        await executor.apply(changeset_id)

    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
        artifact = await db.get(
            TargetArtifact, (endpoint_id, "/Movies", "/A/poster.jpg")
        )
    assert operation.status == "failed"
    assert operation.error
    assert target.read_bytes() == b"original"
    assert backup_count == 0
    assert artifact is None


async def test_upload_oversized_target_fails_without_touching_target(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"12345")
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    source = tmp_path / "downloads" / "poster.jpg"
    write(source, b"AAAA")
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {"target": context, "local_path": str(source)},
            }
        ],
    )
    monkeypatch.setattr("app.pipeline.executor.BACKUP_LIMIT_BYTES", 4)
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
        artifact = await db.get(
            TargetArtifact, (endpoint_id, "/Movies", "/A/poster.jpg")
        )
    assert operation.status == "failed"
    assert operation.error and "备份上限" in operation.error
    assert target.read_bytes() == b"12345"
    assert backup_count == 0
    assert artifact is None


class CountingReadLocalEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.read_bytes_calls: list[tuple[str, int]] = []
        self.hash_file_calls: list[str] = []

    async def read_bytes(self, path: str, limit: int) -> bytes:
        self.read_bytes_calls.append((path, limit))
        return await super().read_bytes(path, limit)

    async def hash_file(self, path: str) -> str | None:
        self.hash_file_calls.append(path)
        return await super().hash_file(path)


async def test_move_large_file_never_reads_content(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    content = b"x" * (2 * 1024 * 1024)
    write(media / "Movies" / "泥面人" / "old.mkv", content)
    library_id = await seed(database, media)
    _, file_id = await add_movie(
        database, library_id, name="泥面人", file_path="/泥面人/old.mkv"
    )
    async with database.session_factory() as db:
        media_file = await db.get(MediaFile, file_id)
        assert media_file is not None
        media_file.size = len(content)
        await db.commit()
    changeset_id = await plan(database, library_id)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint = await db.get(Endpoint, library.endpoint_id)
        assert endpoint is not None
    adapter = CountingReadLocalEndpoint(
        endpoint.id, endpoint.base_url or "", endpoint.root_path
    )
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, tmp_path / "backups"),
        WriteCoordinator(),
    )
    await executor.apply(changeset_id)

    target = media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv"
    assert target.read_bytes() == content
    assert adapter.read_bytes_calls == []
    assert adapter.hash_file_calls == []
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    move_op = next(op for op in operations if op.kind == "move")
    inverse = parse_inverse(move_op.inverse_json)
    assert isinstance(inverse, MoveInverse)
    assert inverse.original_source.path == "/泥面人/old.mkv"
    assert inverse.original_target.path == "/泥面人 (2026)/泥面人 (2026).mkv"
    assert inverse.original_source.root_path == "/Movies"
    assert inverse.original_target.root_path == "/Movies"


async def test_apply_dependency_failure_marks_dependents_failed(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    context, _ = await library_context(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "mkdir",
                "target_path": "/A",
                "payload": {"target": context},
                "status": "failed",
                "error": "目录创建失败",
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/A/movie.nfo",
                "payload": {
                    "target": context,
                    "content": "<movie/>",
                    "content_sha256": canonical_text_digest("<movie/>"),
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
        changeset = await db.get(ChangeSet, changeset_id)
    by_kind = {op.kind: op for op in operations}
    assert by_kind["write_text"].status == "failed"
    assert "依赖操作未就绪" in (by_kind["write_text"].error or "")
    assert by_kind["mkdir"].status == "failed"
    assert not (media / "Movies" / "A" / "movie.nfo").exists()
    assert changeset is not None and changeset.status == "failed"


async def test_apply_move_moves_recorded_artifact_to_target(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", file_path="/A/old.mkv")
    _, endpoint_id = await library_context(database, library_id)
    library = await _library_row(database, library_id)
    async with database.session_factory() as db:
        db.add(
            TargetArtifact(
                endpoint_id=endpoint_id,
                target_root=library.root_path,
                path="/A/old.mkv",
                content_sha256="artifact-sha",
                source_url="https://example.test/source.jpg",
                size=77,
                mtime_ms=1_700_000_000_123,
                last_op_id="op_previous",
                last_changeset_id="cs_previous",
            )
        )
        await db.commit()
    changeset_id = await plan(database, library_id)
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    move_op = next(op for op in operations if op.kind == "move")
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        source_artifact = await db.get(
            TargetArtifact, (endpoint_id, library.root_path, "/A/old.mkv")
        )
        target_artifact = await db.get(
            TargetArtifact,
            (endpoint_id, library.root_path, move_op.target_path),
        )
    assert source_artifact is None
    assert target_artifact is not None
    assert target_artifact.content_sha256 == "artifact-sha"
    assert target_artifact.source_url == "https://example.test/source.jpg"
    assert target_artifact.size == 77
    assert target_artifact.mtime_ms == 1_700_000_000_123
    assert target_artifact.last_op_id == "op_previous"
    assert target_artifact.last_changeset_id == "cs_previous"


async def _library_row(database: Database, library_id: str) -> Library:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        return library


async def test_upload_identical_content_returns_none_inverse_and_records_artifact(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"AAAA")
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    source = tmp_path / "downloads" / "poster.jpg"
    write(source, b"AAAA")
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {"target": context, "local_path": str(source)},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert target.read_bytes() == b"AAAA"
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        artifact = await db.get(
            TargetArtifact, (endpoint_id, "/Movies", "/A/poster.jpg")
        )
        backup_count = await db.scalar(select(func.count()).select_from(Backup))
    assert operation.status == "applied"
    inverse = parse_inverse(operation.inverse_json)
    assert isinstance(inverse, NoneInverse)
    assert backup_count == 0
    assert artifact is not None
    assert artifact.content_sha256 == hashlib.sha256(b"AAAA").hexdigest()
    assert artifact.source_url is None
    assert artifact.size == 4
    assert artifact.mtime_ms == 1_700_000_000_000
    assert artifact.last_op_id == operation.id


async def test_skipped_mkdir_does_not_block_dependent_write(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    (media / "Movies" / "A").mkdir(parents=True)
    library_id = await seed(database, media)
    context, _ = await library_context(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "mkdir",
                "target_path": "/A",
                "payload": {"target": context},
                "status": "skipped",
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/A/movie.nfo",
                "payload": {
                    "target": context,
                    "content": "<movie/>",
                    "content_sha256": canonical_text_digest("<movie/>"),
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert (media / "Movies" / "A" / "movie.nfo").read_text(
        encoding="utf-8"
    ) == "<movie/>"
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
        changeset = await db.get(ChangeSet, changeset_id)
    by_kind = {op.kind: op for op in operations}
    assert by_kind["mkdir"].status == "skipped"
    assert by_kind["write_text"].status == "applied"
    assert changeset is not None and changeset.status == "applied"


async def test_disabled_skipped_mkdir_blocks_dependent_write(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    (media / "Movies" / "A").mkdir(parents=True)
    library_id = await seed(database, media)
    context, _ = await library_context(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "mkdir",
                "target_path": "/A",
                "payload": {"target": context, "enabled": False},
                "status": "skipped",
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/A/movie.nfo",
                "payload": {
                    "target": context,
                    "content": "<movie/>",
                    "content_sha256": canonical_text_digest("<movie/>"),
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    assert not (media / "Movies" / "A" / "movie.nfo").exists()
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
        changeset = await db.get(ChangeSet, changeset_id)
    by_kind = {op.kind: op for op in operations}
    assert by_kind["mkdir"].status == "skipped"
    assert by_kind["write_text"].status == "failed"
    assert "依赖操作未就绪" in (by_kind["write_text"].error or "")
    assert changeset is not None and changeset.status == "failed"


async def test_move_with_different_endpoint_contexts_fails_clearly(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    other = tmp_path / "other"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    context, endpoint_id = await library_context(database, library_id)
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="other", kind="local", base_url=str(other), root_path="/"
        )
        db.add(endpoint)
        await db.commit()
        other_id = endpoint.id
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "move",
                "source_path": "/A/old.mkv",
                "target_path": "/A/new.mkv",
                "payload": {
                    "source": context,
                    "target": {"endpoint_id": other_id, "root_path": "/Movies"},
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)

    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
    assert operation.status == "failed"
    assert operation.error and "跨端点移动" in operation.error
    assert (media / "Movies" / "A" / "old.mkv").exists()
    assert not (other / "Movies" / "A" / "new.mkv").exists()
    assert endpoint_id
