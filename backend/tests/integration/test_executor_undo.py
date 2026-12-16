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
    TargetArtifact,
)
from app.db.session import Database
from app.domain.changeset import DeleteInverse, parse_inverse
from app.domain.digests import canonical_text_digest
from app.domain.target import TargetContext
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.preflight import PreflightService
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services import changeset_service
from app.services.backup_service import BackupStore
from app.services.changeset_service import get_operations
from sqlalchemy import func, select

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


class CountingLocalEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.read_bytes_calls: list[tuple[str, int]] = []
        self.hash_file_calls: list[str] = []
        self._read_marker = 0
        self._hash_marker = 0

    def mark(self) -> None:
        self._read_marker = len(self.read_bytes_calls)
        self._hash_marker = len(self.hash_file_calls)

    @property
    def read_bytes_calls_since_marker(self) -> list[tuple[str, int]]:
        return self.read_bytes_calls[self._read_marker :]

    @property
    def hash_file_calls_since_marker(self) -> list[str]:
        return self.hash_file_calls[self._hash_marker :]

    async def read_bytes(self, path: str, limit: int) -> bytes:
        self.read_bytes_calls.append((path, limit))
        return await super().read_bytes(path, limit)

    async def hash_file(self, path: str) -> str | None:
        self.hash_file_calls.append(path)
        return await super().hash_file(path)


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
                )
            )
        await db.commit()
        return changeset.id


async def fetch_operations(
    database: Database, changeset_id: str
) -> list[ChangeOp]:
    async with database.session_factory() as db:
        return await get_operations(db, changeset_id)


async def artifact_count(database: Database) -> int:
    async with database.session_factory() as db:
        return int(
            await db.scalar(select(func.count()).select_from(TargetArtifact)) or 0
        )


async def library_info(database: Database, library_id: str) -> tuple[str, str]:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        return library.endpoint_id, library.root_path


async def get_artifact(
    database: Database, endpoint_id: str, root_path: str, path: str
) -> TargetArtifact | None:
    async with database.session_factory() as db:
        return await db.get(TargetArtifact, (endpoint_id, root_path, path))


async def executor_with_adapter(
    database: Database,
    library_id: str,
    backup_dir: Path,
    adapter_cls: type[LocalEndpoint],
) -> tuple[ChangesetExecutor, LocalEndpoint]:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint = await db.get(Endpoint, library.endpoint_id)
        assert endpoint is not None
    adapter = adapter_cls(endpoint.id, endpoint.base_url or "", endpoint.root_path)
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, backup_dir),
        WriteCoordinator(),
    )
    return executor, adapter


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
    assert changeset.stats_json["selected"] == 0
    assert item is not None and item.source_path == "/泥面人" and item.status == "matched"
    assert media_file is not None and media_file.path == "/泥面人/old.mkv"
    assert all(op.status == "undone" for op in operations)
    assert all(op.inverse_json is None and op.applied_at is None for op in operations)
    assert all("action" not in (op.payload_json or {}) for op in operations)
    assert all(op.error is None for op in operations)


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
    operations = await fetch_operations(database, changeset_id)
    assert all(op.status == "undone" for op in operations)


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
    assert any(op.status == "undone" for op in operations)


async def test_undo_restores_write_text_backup(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "movie.nfo", b"old")
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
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
    assert operations[0].status == "undone"
    assert operations[0].inverse_json is None
    assert operations[0].applied_at is None
    assert operations[0].error is None
    artifact = await get_artifact(
        database, endpoint_id, root_path, "/泥面人/movie.nfo"
    )
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest("old")
    assert artifact.source_url is None
    assert artifact.size == len(b"old")
    assert artifact.mtime_ms is not None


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


async def test_undo_sets_undone_and_removes_artifact(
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
                "target_path": "/A/new.nfo",
                "payload": {"content": "<movie/>"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    assert await artifact_count(database) == 1

    await executor.undo(changeset_id)

    target = media / "Movies" / "A" / "new.nfo"
    assert not target.exists()
    assert await artifact_count(database) == 0
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert changeset.undone_at is not None
    assert changeset.stats_json["selected"] == 0
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    assert operation.inverse_json is None
    assert operation.applied_at is None
    assert operation.error is None
    assert "action" not in (operation.payload_json or {})


async def test_undo_delete_refuses_when_target_stat_changed(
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
                "target_path": "/A/new.nfo",
                "payload": {"content": "AAAA"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    target = media / "Movies" / "A" / "new.nfo"
    write(target, b"BBBBBB", mtime_ms=1_700_000_111_000)

    await executor.undo(changeset_id)

    assert target.exists()
    assert target.read_bytes() == b"BBBBBB"
    assert await artifact_count(database) == 1
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "applied"
    assert operation.inverse_json is not None
    assert operation.applied_at is not None
    assert operation.error is not None and "已变化" in operation.error
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_delete_allows_when_recorded_mtime_is_none(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/new.nfo",
                "payload": {"content": "AAAA"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        inverse = dict(operation.inverse_json or {})
        inverse["mtime_ms"] = None
        operation.inverse_json = inverse
        artifact = await db.get(
            TargetArtifact, (endpoint_id, root_path, "/A/new.nfo")
        )
        assert artifact is not None
        artifact.mtime_ms = None
        await db.commit()

    await executor.undo(changeset_id)

    target = media / "Movies" / "A" / "new.nfo"
    assert not target.exists()
    assert await artifact_count(database) == 0
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    assert operation.error is None


async def test_undo_delete_refuses_when_artifact_owned_by_other_op(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    first_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/movie.nfo",
                "payload": {"content": "AAAA"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(first_id)
    [first_op] = await fetch_operations(database, first_id)
    first_inverse = parse_inverse(first_op.inverse_json)
    assert isinstance(first_inverse, DeleteInverse)
    assert first_inverse.mtime_ms is not None

    second_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/movie.nfo",
                "payload": {"content": "BBBB"},
            }
        ],
    )
    await executor.apply(second_id)
    target = media / "Movies" / "A" / "movie.nfo"
    assert target.read_bytes() == b"BBBB"
    # Match the stat recorded by the first changeset so only ownership differs.
    os.utime(
        target,
        ns=(first_inverse.mtime_ms * 1_000_000, first_inverse.mtime_ms * 1_000_000),
    )

    await executor.undo(first_id)

    assert target.exists() and target.read_bytes() == b"BBBB"
    [first_op] = await fetch_operations(database, first_id)
    assert first_op.status == "applied"
    assert first_op.error is not None
    assert "已被其他操作覆盖" in first_op.error
    assert "已变化" in first_op.error
    assert await artifact_count(database) == 1
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, first_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_delete_succeeds_when_target_already_absent(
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
                "target_path": "/A/new.nfo",
                "payload": {"content": "AAAA"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    (media / "Movies" / "A" / "new.nfo").unlink()

    await executor.undo(changeset_id)

    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    assert operation.error is None
    assert await artifact_count(database) == 0


async def test_undo_restores_backup_without_reading_target(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "movie.nfo", b"old")
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/movie.nfo",
                "payload": {"content": "<movie/>"},
            }
        ],
    )
    executor, adapter = await executor_with_adapter(
        database, library_id, tmp_path / "backups", CountingLocalEndpoint
    )
    assert isinstance(adapter, CountingLocalEndpoint)
    await executor.apply(changeset_id)
    assert (media / "Movies" / "A" / "movie.nfo").read_bytes() == b"<movie/>"
    adapter.mark()

    await executor.undo(changeset_id)

    assert (media / "Movies" / "A" / "movie.nfo").read_bytes() == b"old"
    assert adapter.read_bytes_calls_since_marker == []
    assert adapter.hash_file_calls_since_marker == []
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    artifact = await get_artifact(database, endpoint_id, root_path, "/A/movie.nfo")
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest("old")
    assert artifact.size == len(b"old")
    assert artifact.mtime_ms is not None


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
async def test_undo_restore_backup_fails_when_backup_invalid(
    database: Database, tmp_path: Path, damage: str
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "movie.nfo", b"old")
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/movie.nfo",
                "payload": {"content": "<movie/>"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    async with database.session_factory() as db:
        backup = await db.scalar(select(Backup))
    assert backup is not None
    backup_path = Path(backup.backup_path)
    if damage == "missing":
        await asyncio.to_thread(backup_path.unlink)
    else:
        await asyncio.to_thread(backup_path.write_bytes, b"tampered")

    await executor.undo(changeset_id)

    target = media / "Movies" / "A" / "movie.nfo"
    assert target.read_bytes() == b"<movie/>"
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "applied"
    assert operation.error is not None
    assert "撤销失败" in operation.error and "备份" in operation.error
    artifact = await get_artifact(database, endpoint_id, root_path, "/A/movie.nfo")
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest("<movie/>")
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_restore_upload_backup_updates_raw_hash(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"BBBB")
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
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
                "payload": {"local_path": str(source)},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    assert target.read_bytes() == b"AAAA"
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
    assert operation.inverse_json is not None
    inverse = parse_inverse(operation.inverse_json)
    assert inverse.kind == "restore_backup"

    await executor.undo(changeset_id)

    assert target.read_bytes() == b"BBBB"
    artifact = await get_artifact(database, endpoint_id, root_path, "/A/poster.jpg")
    assert artifact is not None
    assert artifact.content_sha256 == hashlib.sha256(b"BBBB").hexdigest()
    assert artifact.size == 4
    assert artifact.mtime_ms is not None
    assert artifact.source_url is None
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"


async def test_undo_restore_upload_source_url_clears_artifact_for_preflight(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    target = media / "Movies" / "A" / "poster.jpg"
    write(target, b"BBBB")
    library_id = await seed(database, media)
    endpoint_id, root_path = await library_info(database, library_id)
    poster_url = "https://image.example/poster.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {"source_url": poster_url},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    with respx.mock:
        respx.get(poster_url).mock(
            return_value=httpx.Response(
                200, content=b"AAAA", headers={"Content-Type": "image/jpeg"}
            )
        )
        await executor.apply(changeset_id)
    assert target.read_bytes() == b"AAAA"
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.inverse_json is not None
    assert parse_inverse(operation.inverse_json).kind == "restore_backup"

    await executor.undo(changeset_id)

    assert target.read_bytes() == b"BBBB"
    artifact = await get_artifact(database, endpoint_id, root_path, "/A/poster.jpg")
    assert artifact is not None
    assert artifact.source_url is None
    assert artifact.content_sha256 == hashlib.sha256(b"BBBB").hexdigest()

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint = await db.get(Endpoint, library.endpoint_id)
        assert endpoint is not None
        adapter = LocalEndpoint(
            endpoint.id, endpoint.base_url or "", endpoint.root_path
        )
        resolver = EndpointResolver(db, endpoint, adapter)
        try:
            context = TargetContext(endpoint.id, library.root_path)
            snapshot = await DirectorySnapshot.preload(resolver, {context: {"/A"}})
            service = PreflightService(db, library, endpoint, resolver, snapshot)
            draft = OperationDraft(
                kind="upload",
                item_id=None,
                role="poster",
                source_path=None,
                target_path="/A/poster.jpg",
                payload={"source_url": poster_url},
            )
            [result] = await service.preflight([draft])
        finally:
            await resolver.close()
    assert result.status == "pending"


async def test_partial_apply_then_partial_undo_keeps_remaining_pending(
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
                "target_path": "/A/new.nfo",
                "payload": {"content": "AAAA"},
            },
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/B/new.nfo",
                "payload": {"content": "BBBB"},
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    operations = await fetch_operations(database, changeset_id)
    first_id = next(op.id for op in operations if op.target_path == "/A/new.nfo")
    second_id = next(op.id for op in operations if op.target_path == "/B/new.nfo")
    await executor.apply(changeset_id, [first_id])
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"

    await executor.undo(changeset_id, [first_id])

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    statuses = {op.target_path: op.status for op in operations}
    assert statuses["/A/new.nfo"] == "undone"
    assert statuses["/B/new.nfo"] == "pending"
    assert not (media / "Movies" / "A" / "new.nfo").exists()

    # The remaining pending operation must still be applicable.
    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id
        )
    assert effective == [second_id]


async def test_partial_child_undo_then_predecessor_undo_ends_undone(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {"kind": "mkdir", "target_path": "/A", "payload": {}},
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/file.nfo",
                "payload": {"content": "AAAA"},
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    operations = await fetch_operations(database, changeset_id)
    by_kind = {op.kind: op for op in operations}
    mkdir_id = by_kind["mkdir"].id
    write_id = by_kind["write_text"].id

    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_undo(
            db, changeset_id=changeset_id, op_ids=[write_id]
        )
    assert effective == [write_id]
    await executor.undo(changeset_id, effective)
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"
    statuses = {op.id: op.status for op in operations}
    assert statuses[write_id] == "undone"
    assert statuses[mkdir_id] == "applied"

    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_undo(
            db, changeset_id=changeset_id
        )
    assert effective == [mkdir_id]
    await executor.undo(changeset_id, effective)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert all(op.status == "undone" for op in operations)
    assert not (media / "Movies" / "A").exists()


async def test_undo_move_uses_foreign_endpoint_context(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    mirror_media = tmp_path / "mirror"
    write(mirror_media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        mirror = Endpoint(
            name="mirror", kind="local", base_url=str(mirror_media), root_path="/"
        )
        db.add(mirror)
        await db.commit()
        mirror_id = mirror.id
    context = {"endpoint_id": mirror_id, "root_path": "/Movies"}
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "move",
                "source_path": "/A/old.mkv",
                "target_path": "/A/new.mkv",
                "payload": {"source": context, "target": context},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    old_path = mirror_media / "Movies" / "A" / "old.mkv"
    new_path = mirror_media / "Movies" / "A" / "new.mkv"
    assert not old_path.exists() and new_path.exists()

    await executor.undo(changeset_id)

    assert old_path.exists() and not new_path.exists()
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "undone"


async def test_undo_move_conflict_when_both_paths_exist(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv", b"original")
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "move",
                "source_path": "/A/old.mkv",
                "target_path": "/A/new.mkv",
                "payload": {},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    old_path = media / "Movies" / "A" / "old.mkv"
    new_path = media / "Movies" / "A" / "new.mkv"
    write(old_path, b"conflict")

    await executor.undo(changeset_id)

    assert old_path.read_bytes() == b"conflict"
    assert new_path.read_bytes() == b"original"
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "applied"
    assert operation.error is not None and "撤销失败" in operation.error
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_chain_executes_reverse_order(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "chain" / "A.mkv", b"A", mtime_ms=1_700_000_000_001)
    write(media / "Movies" / "chain" / "B.mkv", b"B", mtime_ms=1_700_000_000_002)
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "rename",
                "source_path": "/chain/A.mkv",
                "target_path": "/chain/B.mkv",
                "payload": {},
            },
            {
                "kind": "rename",
                "source_path": "/chain/B.mkv",
                "target_path": "/chain/C.mkv",
                "payload": {},
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    a_path = media / "Movies" / "chain" / "A.mkv"
    b_path = media / "Movies" / "chain" / "B.mkv"
    c_path = media / "Movies" / "chain" / "C.mkv"
    assert not a_path.exists()
    assert b_path.read_bytes() == b"A"
    assert c_path.read_bytes() == b"B"

    await executor.undo(changeset_id)

    assert a_path.read_bytes() == b"A"
    assert b_path.read_bytes() == b"B"
    assert not c_path.exists()
    operations = await fetch_operations(database, changeset_id)
    assert all(op.status == "undone" and op.error is None for op in operations)


async def test_child_undo_failure_blocks_parent_rmdir(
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
                "kind": "mkdir",
                "target_path": "/A",
                "payload": {},
            },
            {
                "kind": "write_text",
                "role": "nfo",
                "target_path": "/A/file.nfo",
                "payload": {"content": "AAAA"},
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    target = media / "Movies" / "A" / "file.nfo"
    assert target.exists()
    write(target, b"changed-content", mtime_ms=1_700_000_111_000)

    await executor.undo(changeset_id)

    assert target.exists() and target.read_bytes() == b"changed-content"
    assert (media / "Movies" / "A").is_dir()
    operations = await fetch_operations(database, changeset_id)
    by_kind = {op.kind: op for op in operations}
    write_op = by_kind["write_text"]
    mkdir_op = by_kind["mkdir"]
    assert write_op.status == "applied"
    assert write_op.error is not None and "已变化" in write_op.error
    assert mkdir_op.status == "applied"
    assert mkdir_op.error is not None
    assert "依赖操作撤销失败" in mkdir_op.error
    assert write_op.inverse_json is not None
    assert mkdir_op.inverse_json is not None
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_invalid_inverse_keeps_applied_with_explicit_error(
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
                "target_path": "/A/new.nfo",
                "payload": {"content": "AAAA"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
        operation.inverse_json = {"kind": "future"}
        await db.commit()

    await executor.undo(changeset_id)

    target = media / "Movies" / "A" / "new.nfo"
    assert target.exists()
    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "applied"
    assert operation.applied_at is not None
    assert operation.inverse_json == {"kind": "future"}
    assert operation.error is not None
    assert "撤销失败" in operation.error and "撤销记录无效" in operation.error
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "partially_applied"


async def test_undo_rmdir_absent_succeeds(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id = await seed(database, media)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [{"kind": "mkdir", "target_path": "/Gone", "payload": {}}],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(changeset_id)
    directory = media / "Movies" / "Gone"
    assert directory.is_dir()
    directory.rmdir()

    await executor.undo(changeset_id)

    [operation] = await fetch_operations(database, changeset_id)
    assert operation.status == "undone"
    assert operation.error is None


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
    move_op = next(op for op in operations if op.kind == "move")
    assert mkdir_op.status == "applied"
    assert mkdir_op.error and "撤销失败" in mkdir_op.error
    assert move_op.status == "undone"
    assert (media / "Movies" / "泥面人 (2026)" / "keep.txt").exists()
    assert (media / "Movies" / "泥面人" / "old.mkv").exists()
