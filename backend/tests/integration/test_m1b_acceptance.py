import asyncio
import os
import time
from pathlib import Path
from typing import Any

import pytest
from app.core.errors import AppError, ErrorCode
from app.db.models import Endpoint, Library, MediaFile, MediaItem, Run
from app.db.session import Database
from app.services.changeset_service import create_changeset, get_operations
from app.services.run_service import create_run
from app.workers.runner import Runner
from sqlalchemy import select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'm1b.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes, mtime_ms: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(database: Database, media: Path) -> dict[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        movies = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
        )
        tv = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
        )
        db.add_all([movies, tv])
        await db.commit()
        return {"movies": movies.id, "tv": tv.id}


async def wait_run(database: Database, run_id: str) -> Run:
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        async with database.session_factory() as db:
            run = await db.get(Run, run_id)
            if run is not None and run.status in {
                "completed",
                "failed",
                "cancelled",
                "interrupted",
            }:
                return run
        await asyncio.sleep(0.02)
    raise AssertionError("run did not finish")


async def scan_library(runner: Runner, database: Database, library_id: str) -> Run:
    async with database.session_factory() as db:
        run_id = (await create_run(db, library_id=library_id)).id
    runner.wake()
    return await wait_run(database, run_id)


async def top_items(database: Database, library_id: str, kind: str = "movie") -> list[MediaItem]:
    async with database.session_factory() as db:
        return list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library_id, MediaItem.kind == kind
                )
            )
        )


async def test_m1b_acceptance(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "MovieA" / "old.mkv", b"a", 1_700_000_000_001)
    write(media / "Movies" / "MovieB" / "old.mkv", b"b", 1_700_000_000_002)
    write(
        media / "TV" / "Show" / "Season 01" / "e01.mkv",
        b"e1",
        1_700_000_000_101,
    )
    write(
        media / "TV" / "Show" / "Season 01" / "e01.srt",
        b"sub",
        1_700_000_000_102,
    )
    write(
        media / "TV" / "Show" / "Season 01" / "e02.mkv",
        b"e2",
        1_700_000_000_103,
    )
    libraries = await seed(database, media)

    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _empty_providers(),
        poll_interval=0.02,
    )
    runner.start()
    try:
        await scan_library(runner, database, libraries["movies"])
        await scan_library(runner, database, libraries["tv"])
    finally:
        await runner.stop()

    movies = await top_items(database, libraries["movies"])
    assert len(movies) == 2
    movie_a = next(item for item in movies if item.source_path == "/MovieA")

    async with database.session_factory() as db:
        single = await create_changeset(
            db, library_id=libraries["movies"], item_ids=[movie_a.id]
        )
        single_ops = await get_operations(db, single.id)
        assert single.stats_json["items"] == 1
        assert all(
            op.target_path is None or "/MovieB" not in op.target_path
            for op in single_ops
        )

        both = await create_changeset(db, library_id=libraries["movies"])
        assert both.stats_json["items"] == 2
        both_ops = await get_operations(db, both.id)
        assert any(
            op.target_path and op.target_path == "/MovieA/MovieA.mkv"
            for op in both_ops
        )
        assert any(
            op.target_path and op.target_path == "/MovieB/MovieB.mkv"
            for op in both_ops
        )

        tv_changeset = await create_changeset(db, library_id=libraries["tv"])
        tv_ops = await get_operations(db, tv_changeset.id)
        targets = {
            op.role: op.target_path for op in tv_ops if op.role is not None
        }
        assert targets["video"].startswith("/Show/Season 01/Show - S01E")
        assert any(
            op.role == "subtitle"
            and op.target_path == "/Show/Season 01/Show - S01E01.srt"
            for op in tv_ops
        )

        # Already organized → no changes.
        old_path = media / "Movies" / "MovieA" / "old.mkv"
        new_path = media / "Movies" / "MovieA" / "MovieA.mkv"
        os.rename(old_path, new_path)
        media_file = await db.scalar(
            select(MediaFile).where(MediaFile.path == "/MovieA/old.mkv")
        )
        assert media_file is not None
        media_file.path = "/MovieA/MovieA.mkv"
        await db.commit()
        with pytest.raises(AppError) as no_changes:
            await create_changeset(
                db, library_id=libraries["movies"], item_ids=[movie_a.id]
            )
        assert no_changes.value.code is ErrorCode.NO_CHANGES

        # Existing target gets a conflict suffix.
        write(
            media / "TV" / "Show" / "Season 01" / "Show - S01E01.mkv",
            b"occupied",
            1_700_000_000_200,
        )
        conflict = await create_changeset(db, library_id=libraries["tv"])
        conflict_ops = await get_operations(db, conflict.id)
        video_op = next(
            op
            for op in conflict_ops
            if op.role == "video" and op.target_path
            and op.target_path.endswith("S01E01 (1).mkv")
        )
        assert video_op.status == "pending"

        # Missing source is reported as a failed operation without blocking others.
        (media / "TV" / "Show" / "Season 01" / "e02.mkv").unlink()
        partial = await create_changeset(db, library_id=libraries["tv"])
        partial_ops = await get_operations(db, partial.id)
        failed = [op for op in partial_ops if op.status == "failed"]
        pending = [op for op in partial_ops if op.status == "pending"]
        assert failed and failed[0].error == "源文件不存在"
        assert pending


async def _empty_providers() -> dict[str, Any]:
    return {}
