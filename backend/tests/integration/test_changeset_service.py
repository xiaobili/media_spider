import asyncio
from dataclasses import replace
from pathlib import Path

import pytest
from app.core.errors import AppError, ErrorCode, PreflightError
from app.db.models import (
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
    TargetArtifact,
)
from app.db.session import Database
from app.domain.digests import canonical_text_digest
from app.pipeline.planning.preflight import PreflightService
from app.services import changeset_service
from sqlalchemy import func, select, text

from tests.integration.execution_helpers import make_executor


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'changeset.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, size: int = 100, mtime_ms: int = 1_700_000_000_000) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(database: Database, media: Path) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return library.id, endpoint.id


async def add_movie(
    database: Database,
    library_id: str,
    *,
    name: str,
    file_path: str,
    size: int = 100,
    mtime_ms: int = 1_700_000_000_000,
    year: int = 2026,
) -> tuple[str, str]:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="movie",
            source_path=f"/{name}",
            parsed_title=name,
            year=year,
            status="parsed",
            metadata_json={"title": name, "year": year},
            confidence=90,
        )
        db.add(item)
        await db.flush()
        media_file = MediaFile(
            item_id=item.id,
            path=file_path,
            role="video",
            size=size,
            mtime_ms=mtime_ms,
            last_seen_at="2026-01-01T00:00:00.000Z",
        )
        db.add(media_file)
        await db.commit()
        return item.id, media_file.id


async def test_create_changeset_persists_operations(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id, _ = await seed(database, media)
    item_id, _ = await add_movie(
        database, library_id, name="泥面人", file_path="/泥面人/old.mkv"
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)

    assert changeset.status == "planned"
    assert changeset.stats_json == {
        "selected": 2,
        "items": 1,
        "ops": 2,
        "skipped_noop": 0,
        "auto": 0,
        "review": 2,
    }
    assert [op.kind for op in operations] == ["mkdir", "move"]
    assert operations[1].item_id == item_id
    assert operations[1].target_path == "/泥面人 (2026)/泥面人 (2026).mkv"
    assert operations[1].payload_json["reason"] == "按命名模板整理"


async def test_no_changes_raises_conflict(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv")
    library_id, _ = await seed(database, media)
    await add_movie(
        database,
        library_id,
        name="泥面人",
        file_path="/泥面人 (2026)/泥面人 (2026).mkv",
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.create_changeset(db, library_id=library_id)

    assert error.value.code is ErrorCode.NO_CHANGES


async def test_all_preflight_failures_raise_422(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id, _ = await seed(database, media)
    await add_movie(
        database, library_id, name="泥面人", file_path="/泥面人/missing.mkv"
    )

    async with database.session_factory() as db:
        with pytest.raises(PreflightError):
            await changeset_service.create_changeset(db, library_id=library_id)
        count = await db.scalar(select(func.count()).select_from(ChangeSet))

    assert count == 0


async def test_mixed_preflight_keeps_failed_operation(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "Good" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(database, library_id, name="Good", file_path="/Good/old.mkv")
    await add_movie(
        database, library_id, name="Bad", file_path="/Bad/missing.mkv"
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)

    failed = [op for op in operations if op.status == "failed"]
    assert len(failed) == 1
    assert failed[0].error == "源文件不存在"
    assert changeset.stats_json["selected"] >= 1
    assert changeset.stats_json["review"] == changeset.stats_json["selected"]


async def test_changed_source_fails_preflight(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv", size=200)
    library_id, _ = await seed(database, media)
    await add_movie(
        database,
        library_id,
        name="泥面人",
        file_path="/泥面人/old.mkv",
        size=100,
    )

    async with database.session_factory() as db:
        with pytest.raises(PreflightError):
            await changeset_service.create_changeset(db, library_id=library_id)


async def test_patch_operation_target_and_enabled(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)
        video = next(op for op in operations if op.role == "video")

        updated = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            target_path="/泥面人 (2026)/自定义.mkv",
            target_provided=True,
        )
        assert updated.target_path == "/泥面人 (2026)/自定义.mkv"
        assert updated.status == "pending"

        disabled = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            enabled=False,
        )
        assert disabled.status == "skipped"
        refreshed = await changeset_service.get_changeset(db, changeset.id)
        assert refreshed.stats_json["selected"] == 1
        assert refreshed.stats_json["review"] == 1

        enabled_again = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            enabled=True,
        )
        assert enabled_again.status == "pending"


async def test_update_operation_does_not_lock_writes_during_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Preflight performs provider I/O; it must run without a write transaction.

    A pending edit flushed before preflight holds SQLite's single writer lock
    for the whole network round trip, so concurrent writers (an apply or the
    session touch) fail with "database is locked".
    """
    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'locked.db'}", busy_timeout_ms=100
    )
    await database.create_all()
    try:
        media = tmp_path / "media"
        write(media / "Movies" / "泥面人" / "old.mkv")
        library_id, _ = await seed(database, media)
        await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")

        async with database.session_factory() as db:
            changeset = await changeset_service.create_changeset(
                db, library_id=library_id
            )
            operations = await changeset_service.get_operations(db, changeset.id)
            video = next(op for op in operations if op.role == "video")
            changeset_id = changeset.id
            video_id = video.id

        inside = asyncio.Event()
        release = asyncio.Event()

        async def blocking_preflight(
            service: PreflightService, operations: object
        ) -> list[object]:
            await service.db.execute(text("select 1"))
            inside.set()
            await release.wait()
            return [replace(op, status="pending") for op in operations]  # type: ignore[arg-type]

        monkeypatch.setattr(PreflightService, "preflight", blocking_preflight)

        async def patch() -> None:
            async with database.session_factory() as db:
                await changeset_service.update_operation(
                    db,
                    changeset_id=changeset_id,
                    operation_id=video_id,
                    target_path="/泥面人 (2026)/自定义.mkv",
                    target_provided=True,
                )

        task = asyncio.create_task(patch())
        await asyncio.wait_for(inside.wait(), timeout=5)
        try:
            async with database.session_factory() as db:
                await db.execute(text("UPDATE change_sets SET status = status"))
                await db.commit()
        finally:
            release.set()
            await asyncio.wait_for(task, timeout=5)
    finally:
        await database.dispose()


async def test_patch_conflicting_target_marks_failed(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    write(media / "Movies" / "泥面人" / "occupied.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)
        video = next(op for op in operations if op.role == "video")

        updated = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            target_path="/泥面人/occupied.mkv",
            target_provided=True,
        )

    assert updated.status == "failed"
    assert updated.error == "目标路径已存在"


async def test_patch_rejects_non_planned_changeset(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(database, library_id, name="泥面人", file_path="/泥面人/old.mkv")

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        changeset.status = "applied"
        await db.commit()
        operations = await changeset_service.get_operations(db, changeset.id)

        with pytest.raises(AppError) as error:
            await changeset_service.update_operation(
                db,
                changeset_id=changeset.id,
                operation_id=operations[0].id,
                enabled=False,
            )

    assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID


async def test_failed_operation_is_persisted(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "Good" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(database, library_id, name="Good", file_path="/Good/old.mkv")
    await add_movie(database, library_id, name="Bad", file_path="/Bad/missing.mkv")

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        failed = list(
            await db.scalars(
                select(ChangeOp).where(
                    ChangeOp.changeset_id == changeset.id,
                    ChangeOp.status == "failed",
                )
            )
        )

    assert failed and failed[0].error == "源文件不存在"


async def test_generated_plan_reuses_artifacts_across_changesets(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(database, media)
    await add_movie(database, library_id, name="A", file_path="/A/old.mkv")
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {"metadata_target": "source"}
        await db.commit()

    async with database.session_factory() as db:
        first = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        first_ops = await changeset_service.get_operations(db, first.id)
        first_id = first.id

    nfo_op = next(op for op in first_ops if op.role == "movie_nfo")
    content = nfo_op.payload_json["content"]
    digest = canonical_text_digest(content)
    assert nfo_op.content_sha256 == digest

    executor = await make_executor(database, library_id, tmp_path / "backups")
    await executor.apply(first_id)

    target_fs = media / "Movies" / nfo_op.target_path.lstrip("/")
    assert target_fs.read_bytes() == content.encode()
    async with database.session_factory() as db:
        artifact = await db.get(
            TargetArtifact,
            (endpoint_id, "/Movies", nfo_op.target_path),
        )
    assert artifact is not None
    assert artifact.content_sha256 == digest
    assert artifact.last_op_id == nfo_op.id
    assert artifact.last_changeset_id == first_id
    assert artifact.size == len(content.encode())
    assert artifact.mtime_ms is not None

    # A second item forces a new plan while the already-written NFO from the
    # first changeset stays reusable through its recorded artifact.
    write(media / "Movies" / "B" / "old.mkv")
    await add_movie(database, library_id, name="B", file_path="/B/old.mkv")
    async with database.session_factory() as db:
        second = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        second_ops = await changeset_service.get_operations(db, second.id)
        artifact = await db.get(
            TargetArtifact,
            (endpoint_id, "/Movies", nfo_op.target_path),
        )

    reused_nfo = [
        op
        for op in second_ops
        if op.role == "movie_nfo" and op.target_path == nfo_op.target_path
    ]
    assert reused_nfo and all(op.status == "skipped" for op in reused_nfo)
    assert all(
        op.status != "pending"
        for op in second_ops
        if op.kind == "write_text" and op.target_path == nfo_op.target_path
    )
    assert second.stats_json["skipped_noop"] >= 1
    assert any(op.status == "pending" for op in second_ops)
    assert artifact is not None
    assert artifact.last_op_id == nfo_op.id
    assert artifact.last_changeset_id == first_id


async def test_patch_rejects_conflicting_target_in_same_changeset(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "B" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(
        database, library_id, name="A", file_path="/A/old.mkv", year=2020
    )
    await add_movie(
        database, library_id, name="B", file_path="/B/old.mkv", year=2021
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)
        moves = [op for op in operations if op.kind == "move"]
        assert len(moves) == 2
        first, second = moves
        original_target = first.target_path
        second_id = second.id
        second_target = second.target_path

        with pytest.raises(AppError) as error:
            await changeset_service.update_operation(
                db,
                changeset_id=changeset.id,
                operation_id=first.id,
                target_path=second_target,
                target_provided=True,
            )

        assert error.value.code is ErrorCode.PATH_CONFLICT
        assert second_id in error.value.message

    async with database.session_factory() as db:
        stored = await db.get(ChangeOp, first.id)
    assert stored is not None
    assert stored.target_path == original_target
    assert stored.status == "pending"


async def test_target_missing_new_write_pending(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, _ = await seed(database, media)
    await add_movie(
        database, library_id, name="A", file_path="/A/old.mkv", year=2020
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {"metadata_target": "source"}
        await db.commit()
        changeset = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        operations = await changeset_service.get_operations(db, changeset.id)

    nfo_op = next(op for op in operations if op.role == "movie_nfo")
    assert nfo_op.target_path == "/A (2020)/movie.nfo"
    assert nfo_op.status == "pending"
    assert nfo_op.error is None
    assert nfo_op.content_sha256 == canonical_text_digest(
        nfo_op.payload_json["content"]
    )
