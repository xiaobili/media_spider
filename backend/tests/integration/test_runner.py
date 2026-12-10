import asyncio
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from app.core.errors import AppError, ErrorCode
from app.db.models import Endpoint, Library, MediaItem, Run, RunLog
from app.db.session import Database
from app.domain.enums import MediaType
from app.providers.base import CandidateData, EpisodeMeta, Metadata, ScrapeQuery, SeasonMetadata
from app.services.run_service import cancel_run, create_run, recover_interrupted_runs, retry_run
from app.services.scan_service import ScanStats
from app.workers.runner import Runner
from sqlalchemy import select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'runner.db'}")
    await database.create_all()
    yield database
    await database.dispose()


class FakeProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    def __init__(self, *, title: str, year: int) -> None:
        self.title = title
        self.year = year
        self.searches: list[ScrapeQuery] = []

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        self.searches.append(query)
        return [
            CandidateData(
                provider="tmdb",
                provider_id="1",
                title=self.title,
                original_title=None,
                year=self.year,
                media_type=MediaType.TV,
                rating=9.0,
            )
        ]

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        return Metadata(
            provider="tmdb",
            provider_id=provider_id,
            title=self.title,
            original_title=None,
            year=self.year,
        )

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        return SeasonMetadata(season=season)

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        return []

    async def aclose(self) -> None:
        return None


def write(path: Path, content: bytes, mtime_ms: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    import os

    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed_library(database: Database, media: Path) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url=str(media), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return endpoint.id, library.id


async def wait_for_run(database: Database, run_id: str, statuses: set[str]) -> Run:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        async with database.session_factory() as db:
            run = await db.get(Run, run_id)
            if run is not None and run.status in statuses:
                return run
        await asyncio.sleep(0.02)
    raise AssertionError(f"run {run_id} did not reach {statuses}")


async def test_runner_completes_scan_and_scrape(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "e01.mkv", b"v1", 1_700_000_000_001)
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        run = await create_run(db, library_id=library_id)
        run_id = run.id
    provider = FakeProvider(title="Show", year=2023)
    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({"tmdb": provider}),
        poll_interval=0.05,
    )
    runner.start()
    try:
        runner.wake()
        completed = await wait_for_run(database, run_id, {"completed", "failed"})
    finally:
        await runner.stop()

    assert completed.status == "completed"
    assert completed.stage == "done"
    assert completed.stats_json["processed"] == 1
    assert completed.stats_json["matched"] == 1
    async with database.session_factory() as db:
        item = await db.scalar(
            select(MediaItem).where(
                MediaItem.library_id == library_id, MediaItem.kind == "tv"
            )
        )
        logs = await db.scalar(
            select(RunLog).where(RunLog.run_id == run_id).limit(1)
        )
    assert item is not None and item.status == "matched"
    assert logs is not None


async def _providers(values: dict[str, Any]) -> dict[str, Any]:
    return values


async def test_rescrape_skips_scan_and_scrapes_scope_once(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="tv",
            source_path="/Show",
            parsed_title="Show",
            year=2023,
            status="matched",
        )
        db.add(item)
        await db.commit()
        item_id = item.id
        run = await create_run(
            db,
            library_id=library_id,
            scope_item_id=item_id,
            kind="rescrape",
        )
        run_id = run.id

    calls = {"scan": 0}

    class FailScan:
        def __init__(self, _db: Any) -> None:
            pass

        async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
            calls["scan"] += 1
            raise AssertionError("scan must not run for rescrape")

    import app.workers.runner as runner_module

    monkeypatch.setattr(runner_module, "ScanService", FailScan)
    provider = FakeProvider(title="Show", year=2023)
    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({"tmdb": provider}),
        poll_interval=0.05,
    )
    runner.start()
    try:
        runner.wake()
        completed = await wait_for_run(database, run_id, {"completed", "failed"})
    finally:
        await runner.stop()

    assert completed.status == "completed"
    assert calls["scan"] == 0
    assert completed.stats_json["scanned"] == 0
    assert completed.stats_json["processed"] == 1
    assert completed.stats_json["matched"] == 1
    assert len(provider.searches) == 1


async def test_retry_preserves_rescrape_kind(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="tv",
            source_path="/Show",
            parsed_title="Show",
            status="matched",
        )
        db.add(item)
        await db.flush()
        run = await create_run(
            db,
            library_id=library_id,
            scope_item_id=item.id,
            kind="rescrape",
        )
        run.status = "failed"
        await db.commit()
        retried = await retry_run(db, run_id=run.id)

    assert retried.kind == "rescrape"
    assert retried.scope_item_id == item.id


async def test_runner_without_providers_marks_needs_review(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "e01.mkv", b"v1", 1_700_000_000_001)
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        run_id = (await create_run(db, library_id=library_id)).id
    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({}),
        poll_interval=0.05,
    )
    runner.start()
    try:
        runner.wake()
        completed = await wait_for_run(database, run_id, {"completed", "failed"})
    finally:
        await runner.stop()

    assert completed.status == "completed"
    assert completed.stats_json["needs_review"] == 1
    async with database.session_factory() as db:
        item = await db.scalar(
            select(MediaItem).where(
                MediaItem.library_id == library_id, MediaItem.kind == "tv"
            )
        )
    assert item is not None and item.status == "needs_review"


async def test_cancel_queued_run(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        run = await create_run(db, library_id=library_id)
        run_id = run.id
        cancelled = await cancel_run(db, run_id)

    assert cancelled.status == "cancelled"
    assert cancelled.finished_at is not None
    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await cancel_run(db, run_id)
    assert error.value.code is ErrorCode.RUN_NOT_CANCELLABLE


async def test_cancel_running_run(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "e01.mkv", b"v1", 1_700_000_000_001)
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        run_id = (await create_run(db, library_id=library_id)).id

    started = asyncio.Event()
    release = asyncio.Event()

    class SlowScanService:
        def __init__(self, db: Any) -> None:
            self.db = db

        async def execute(self, run: Run, library: Library, endpoint: Endpoint) -> ScanStats:
            started.set()
            await release.wait()
            return ScanStats()

    import app.workers.runner as runner_module

    monkeypatch.setattr(runner_module, "ScanService", SlowScanService)
    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({}),
        poll_interval=0.05,
    )
    runner.start()
    try:
        runner.wake()
        await asyncio.wait_for(started.wait(), timeout=5)
        async with database.session_factory() as db:
            await cancel_run(db, run_id)
        runner.request_cancel(run_id)
        release.set()
        cancelled = await wait_for_run(
            database, run_id, {"cancelled", "interrupted", "failed"}
        )
    finally:
        await runner.stop()

    assert cancelled.status == "cancelled"


async def test_recover_interrupted_runs(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        run = Run(library_id=library_id, status="running", scan_mode="incremental")
        db.add(run)
        await db.commit()
        run_id = run.id

    async with database.session_factory() as db:
        count = await recover_interrupted_runs(db)

    async with database.session_factory() as db:
        stored = await db.get(Run, run_id)
    assert count == 1
    assert stored is not None and stored.status == "interrupted"
    assert stored.finished_at is not None


async def test_create_run_rejects_active_library_run(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        await create_run(db, library_id=library_id)
        with pytest.raises(AppError) as error:
            await create_run(db, library_id=library_id)

    assert error.value.code is ErrorCode.RUN_ACTIVE


async def test_create_run_validates_scope(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    media.mkdir()
    _, library_id = await seed_library(database, media,)
    async with database.session_factory() as db:
        other_library = Library(
            name="Other",
            endpoint_id=(
                await db.scalar(select(Endpoint).limit(1))
            ).id,  # type: ignore[union-attr]
            root_path="/Other",
            media_type="tv",
        )
        db.add(other_library)
        await db.flush()
        foreign = MediaItem(
            library_id=other_library.id,
            kind="tv",
            source_path="/Other/Show",
            status="parsed",
        )
        db.add(foreign)
        await db.commit()
        with pytest.raises(AppError) as error:
            await create_run(db, library_id=library_id, scope_item_id=foreign.id)

    assert error.value.code is ErrorCode.VALIDATION_ERROR
