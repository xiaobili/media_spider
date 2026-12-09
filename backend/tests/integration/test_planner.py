from pathlib import Path

import pytest
from app.adapters.local import LocalEndpoint
from app.core.errors import ValidationError
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.domain.enums import MediaType
from app.domain.naming import DEFAULT_TEMPLATES
from app.pipeline.planner import PlanDraft, Planner


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'planner.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes = b"x", mtime_ms: int = 1_700_000_000_000) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(
    database: Database, media: Path, *, root_path: str, media_type: str
) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"ep-{media_type}", kind="local", base_url=str(media), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name=f"lib-{media_type}",
            endpoint_id=endpoint.id,
            root_path=root_path,
            media_type=media_type,
            provider_priority_json=["tmdb"],
        )
        db.add(library)
        await db.commit()
        return library.id, endpoint.id


async def add_item(
    database: Database,
    library_id: str,
    *,
    kind: str,
    path: str,
    title: str | None = None,
    year: int | None = None,
    season: int | None = None,
    episode: int | None = None,
    parent_id: str | None = None,
    status: str = "parsed",
    metadata: dict | None = None,
    confidence: int | None = 90,
) -> str:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            parent_id=parent_id,
            kind=kind,
            source_path=path,
            parsed_title=title,
            year=year,
            season=season,
            episode_start=episode,
            episode_end=episode,
            status=status,
            metadata_json=metadata or {},
            confidence=confidence,
        )
        db.add(item)
        await db.commit()
        return item.id


async def add_file(
    database: Database,
    item_id: str,
    path: str,
    role: str = "video",
    *,
    size: int = 100,
    mtime_ms: int = 1_700_000_000_000,
) -> str:
    async with database.session_factory() as db:
        media_file = MediaFile(
            item_id=item_id,
            path=path,
            role=role,
            size=size,
            mtime_ms=mtime_ms,
            last_seen_at="2026-01-01T00:00:00.000Z",
        )
        db.add(media_file)
        await db.commit()
        return media_file.id


async def run_plan(
    database: Database,
    library_id: str,
    endpoint_id: str,
    template: str,
    item_ids: list[str] | None = None,
) -> PlanDraft:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(db, library, endpoint, adapter, template)
        return await planner.plan(item_ids)


async def test_movie_plan_creates_directory_and_move(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/泥面人",
        title="泥面人",
        year=2026,
        metadata={"title": "泥面人", "year": 2026},
    )
    await add_file(database, item_id, "/泥面人/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert plan.top_item_ids == [item_id]
    assert plan.operations[0].kind == "mkdir"
    assert plan.operations[0].target_path == "/泥面人 (2026)"
    moves = [op for op in plan.operations if op.kind == "move"]
    assert len(moves) == 1
    assert moves[0].target_path == "/泥面人 (2026)/泥面人 (2026).mkv"


async def test_already_organized_movie_is_noop(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/泥面人 (2026)",
        title="泥面人",
        year=2026,
    )
    await add_file(database, item_id, "/泥面人 (2026)/泥面人 (2026).mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert plan.operations == []
    assert plan.skipped_noop >= 1


async def test_tv_plan_moves_subtitles_and_nfo(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "old.mkv")
    write(media / "TV" / "Show" / "Season 01" / "old.zh.srt")
    write(media / "TV" / "Show" / "Season 01" / "old.nfo")
    write(media / "TV" / "Show" / "poster.jpg")
    library_id, endpoint_id = await seed(
        database, media, root_path="/TV", media_type="tv"
    )
    show = await add_item(database, library_id, kind="tv", path="/Show", title="Show", year=2023)
    season = await add_item(
        database,
        library_id,
        kind="season",
        path="/Show/Season 01",
        season=1,
        parent_id=show,
    )
    episode = await add_item(
        database,
        library_id,
        kind="episode",
        path="/Show/Season 01/old.mkv",
        season=1,
        episode=1,
        parent_id=season,
    )
    await add_file(database, episode, "/Show/Season 01/old.mkv")
    await add_file(database, episode, "/Show/Season 01/old.zh.srt", "subtitle")
    await add_file(database, episode, "/Show/Season 01/old.nfo", "nfo")
    await add_file(database, show, "/Show/poster.jpg", "poster")

    plan = await run_plan(database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.TV])

    targets = {
        op.role: op.target_path for op in plan.operations if op.role is not None
    }
    assert targets["video"] == "/Show/Season 01/Show - S01E01.mkv"
    assert targets["subtitle"] == "/Show/Season 01/Show - S01E01.zh.srt"
    assert targets["nfo"] == "/Show/Season 01/Show - S01E01.nfo"
    assert "poster" not in targets
    assert plan.skipped_noop >= 2


async def test_flat_tv_creates_one_shared_season_directory(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "e01.mkv")
    write(media / "TV" / "Show" / "e02.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/TV", media_type="tv"
    )
    show = await add_item(database, library_id, kind="tv", path="/Show", title="Show", year=2023)
    for index in (1, 2):
        episode = await add_item(
            database,
            library_id,
            kind="episode",
            path=f"/Show/e0{index}.mkv",
            season=1,
            episode=index,
            parent_id=show,
        )
        await add_file(database, episode, f"/Show/e0{index}.mkv")

    plan = await run_plan(database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.TV])

    mkdirs = [op for op in plan.operations if op.kind == "mkdir"]
    assert len(mkdirs) == 1
    assert mkdirs[0].target_path == "/Show/Season 01"
    assert len([op for op in plan.operations if op.kind == "move"]) == 2


async def test_target_conflict_gets_suffix(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "old.mkv")
    write(media / "TV" / "Show" / "Season 01" / "Show - S01E01.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/TV", media_type="tv"
    )
    show = await add_item(database, library_id, kind="tv", path="/Show", title="Show", year=2023)
    season = await add_item(
        database, library_id, kind="season", path="/Show/Season 01", season=1, parent_id=show
    )
    episode = await add_item(
        database,
        library_id,
        kind="episode",
        path="/Show/Season 01/old.mkv",
        season=1,
        episode=1,
        parent_id=season,
    )
    await add_file(database, episode, "/Show/Season 01/old.mkv")

    plan = await run_plan(database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.TV])

    video_op = next(op for op in plan.operations if op.role == "video")
    assert video_op.target_path == "/Show/Season 01/Show - S01E01 (1).mkv"


async def test_multi_select_only_plans_requested_top(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    for name in ("A", "B"):
        write(media / "Movies" / name / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    first = await add_item(database, library_id, kind="movie", path="/A", title="A", year=2020)
    second = await add_item(database, library_id, kind="movie", path="/B", title="B", year=2021)
    await add_file(database, first, "/A/old.mkv")
    await add_file(database, second, "/B/old.mkv")

    plan = await run_plan(
        database,
        library_id,
        endpoint_id,
        DEFAULT_TEMPLATES[MediaType.MOVIE],
        item_ids=[first],
    )

    assert plan.top_item_ids == [first]
    assert all(
        op.target_path is None or "B" not in op.target_path for op in plan.operations
    )


async def test_selecting_episode_is_rejected(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id, endpoint_id = await seed(
        database, media, root_path="/TV", media_type="tv"
    )
    episode = await add_item(database, library_id, kind="episode", path="/Show/e01.mkv")

    with pytest.raises(ValidationError):
        await run_plan(
            database,
            library_id,
            endpoint_id,
            DEFAULT_TEMPLATES[MediaType.TV],
            item_ids=[episode],
        )


async def test_movie_in_anime_library_uses_movie_template(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Anime" / "Movie" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Anime", media_type="anime"
    )
    item_id = await add_item(
        database, library_id, kind="movie", path="/Movie", title="Movie", year=2020
    )
    await add_file(database, item_id, "/Movie/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.ANIME]
    )

    move = next(op for op in plan.operations if op.kind == "move")
    assert move.target_path == "/Movie (2020)/Movie (2020).mkv"
