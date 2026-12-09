import asyncio
import time
from pathlib import Path
from typing import Any, ClassVar

import pytest
from app.db.models import Endpoint, Library, MediaItem, Run
from app.db.session import Database
from app.domain.enums import MediaType
from app.providers.base import CandidateData, EpisodeMeta, Metadata, ScrapeQuery, SeasonMetadata
from app.services.run_service import create_run
from app.workers.runner import Runner
from sqlalchemy import select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'acceptance.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes, mtime_ms: int) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


class FakeProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        if not query.titles:
            return []
        return [
            CandidateData(
                provider="tmdb",
                provider_id=f"tmdb-{query.titles[0]}",
                title=query.titles[0],
                original_title=None,
                year=query.year,
                media_type=query.media_type,
                rating=9.0,
            )
        ]

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        title = provider_id.removeprefix("tmdb-")
        return Metadata(
            provider="tmdb",
            provider_id=provider_id,
            title=title,
            original_title=None,
            year=None,
        )

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        return SeasonMetadata(season=season)

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        return []

    async def aclose(self) -> None:
        return None


async def seed(database: Database, media: Path) -> dict[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url=str(media), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        movie_library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
        )
        tv_library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
        )
        db.add_all([movie_library, tv_library])
        await db.commit()
        return {"movies": movie_library.id, "tv": tv_library.id}


async def wait_terminal(database: Database, run_id: str) -> Run:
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


async def run_library(
    runner: Runner,
    database: Database,
    library_id: str,
    *,
    scan_mode: str = "incremental",
    scope: str | None = None,
) -> Run:
    async with database.session_factory() as db:
        run = await create_run(
            db, library_id=library_id, scan_mode=scan_mode, scope_item_id=scope
        )
        run_id = run.id
    runner.wake()
    return await wait_terminal(database, run_id)


async def fetch_items(database: Database, library_id: str, kind: str) -> list[MediaItem]:
    async with database.session_factory() as db:
        return list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library_id, MediaItem.kind == kind
                )
            )
        )


async def test_m1a_acceptance(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    for index, movie in enumerate(("MovieA", "MovieB", "MovieC"), start=1):
        write(
            media / "Movies" / movie / "1080p.mkv",
            f"movie-{index}".encode(),
            1_700_000_000_000 + index,
        )
    write(
        media / "TV" / "Show" / "Season 01" / "e01.mkv",
        b"episode-1",
        1_700_000_000_100,
    )
    write(
        media / "TV" / "Show" / "Season 01" / "e02.mkv",
        b"episode-2",
        1_700_000_000_101,
    )
    libraries = await seed(database, media)

    runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({"tmdb": FakeProvider()}),
        poll_interval=0.02,
    )
    runner.start()
    try:
        movie_run = await run_library(runner, database, libraries["movies"])
        tv_run = await run_library(runner, database, libraries["tv"])

        assert movie_run.status == "completed"
        assert movie_run.stats_json["processed"] == 3
        assert movie_run.stats_json["matched"] == 3
        assert len(await fetch_items(database, libraries["movies"], "movie")) == 3

        assert tv_run.stats_json["processed"] == 2
        assert tv_run.stats_json["matched"] == 1
        assert len(await fetch_items(database, libraries["tv"], "tv")) == 1
        assert len(await fetch_items(database, libraries["tv"], "season")) == 1
        assert len(await fetch_items(database, libraries["tv"], "episode")) == 2

        incremental_movies = await run_library(runner, database, libraries["movies"])
        incremental_tv = await run_library(runner, database, libraries["tv"])
        assert incremental_movies.stats_json["processed"] == 0
        assert incremental_movies.stats_json["skipped"] == 3
        assert incremental_tv.stats_json["processed"] == 0
        assert incremental_tv.stats_json["skipped"] == 2

        full_tv = await run_library(
            runner, database, libraries["tv"], scan_mode="full"
        )
        assert full_tv.stats_json["processed"] == 2
        assert full_tv.stats_json["skipped"] == 0

        write(
            media / "TV" / "Show" / "Season 01" / "e03.mkv",
            b"episode-3",
            1_700_000_000_102,
        )
        show = next(
            item
            for item in await fetch_items(database, libraries["tv"], "tv")
            if item.source_path == "/Show"
        )
        scoped = await run_library(
            runner, database, libraries["tv"], scope=show.id
        )
        assert scoped.stats_json["processed"] == 1
        assert len(await fetch_items(database, libraries["tv"], "episode")) == 3

        (media / "Movies" / "MovieA" / "1080p.mkv").unlink()
        missing_run = await run_library(runner, database, libraries["movies"])
        assert missing_run.stats_json["missing"] == 1
        movie_a = next(
            item
            for item in await fetch_items(database, libraries["movies"], "movie")
            if item.source_path == "/MovieA"
        )
        assert movie_a.status == "missing"
    finally:
        await runner.stop()

    write(
        media / "Movies" / "MovieD" / "1080p.mkv", b"movie-4", 1_700_000_000_200
    )
    no_provider_runner = Runner(
        database,
        secret="test",
        provider_factory=lambda _db: _providers({}),
        poll_interval=0.02,
    )
    no_provider_runner.start()
    try:
        no_provider = await run_library(
            no_provider_runner, database, libraries["movies"]
        )
    finally:
        await no_provider_runner.stop()

    assert no_provider.status == "completed"
    assert no_provider.stats_json["processed"] == 1
    assert no_provider.stats_json["needs_review"] == 1
    movie_d = next(
        item
        for item in await fetch_items(database, libraries["movies"], "movie")
        if item.source_path == "/MovieD"
    )
    assert movie_d.status == "needs_review"


async def _providers(values: dict[str, Any]) -> dict[str, Any]:
    return values
