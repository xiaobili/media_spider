"""Integration tests for planner gate propagation (M5 Task 2)."""

import os
from pathlib import Path

import pytest
from app.adapters.local import LocalEndpoint
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.domain.enums import MediaType
from app.domain.naming import DEFAULT_TEMPLATES
from app.pipeline.planner import PlanDraft, Planner


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'gating.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes = b"video") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


async def seed(
    database: Database,
    media: Path,
    *,
    media_type: str = "movie",
) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"ep-{media_type}", kind="local", base_url=str(media), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        root = "/Movies" if media_type == "movie" else "/TV"
        library = Library(
            name=f"lib-{media_type}",
            endpoint_id=endpoint.id,
            root_path=root,
            media_type=media_type,
            strm_options_json={"metadata_target": "source"},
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
    status: str = "matched",
    confidence: int | None = 90,
    metadata: dict | None = None,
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
            confidence=confidence,
            metadata_json=metadata or {},
        )
        db.add(item)
        await db.commit()
        return item.id


async def add_file(database: Database, item_id: str, path: str) -> None:
    async with database.session_factory() as db:
        db.add(
            MediaFile(
                item_id=item_id,
                path=path,
                role="video",
                size=5,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()


async def run_plan(
    database: Database, library_id: str, endpoint_id: str, media_type: str
) -> PlanDraft:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType(media_type)]
        )
        return await planner.plan(None)


def user_ops(plan: PlanDraft) -> list:
    return [op for op in plan.operations if op.kind != "mkdir"]


async def test_movie_ops_inherit_top_confidence_and_status(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(database, media)
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        confidence=95,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(database, library_id, endpoint_id, "movie")

    ops = user_ops(plan)
    assert ops
    assert {op.confidence for op in ops} == {95}
    assert all(op.payload["gate_status"] == "matched" for op in ops)
    assert all(op.payload.get("gate_hard_rule") is not True for op in ops)


async def test_year_mismatch_marks_hard_rule(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(database, media)
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        confidence=95,
        metadata={"title": "A", "year": 2010},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(database, library_id, endpoint_id, "movie")

    assert all(op.payload.get("gate_hard_rule") is True for op in user_ops(plan))


async def test_tv_episode_ops_use_top_status_and_confidence(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "e01.mkv")
    library_id, endpoint_id = await seed(database, media, media_type="tv")
    show_id = await add_item(
        database,
        library_id,
        kind="tv",
        path="/Show",
        title="Show",
        year=2020,
        status="needs_review",
        confidence=100,
        metadata={"title": "Show", "year": 2020},
    )
    season_id = await add_item(
        database,
        library_id,
        kind="season",
        path="/Show/Season 01",
        season=1,
        parent_id=show_id,
        confidence=100,
    )
    episode_id = await add_item(
        database,
        library_id,
        kind="episode",
        path="/Show/Season 01/e01.mkv",
        season=1,
        episode=1,
        parent_id=season_id,
        confidence=100,
        metadata={"title": "Pilot", "season": 1, "episode": 1},
    )
    await add_file(database, episode_id, "/Show/Season 01/e01.mkv")

    plan = await run_plan(database, library_id, endpoint_id, "tv")

    ops = user_ops(plan)
    assert ops
    assert {op.confidence for op in ops} == {100}
    assert all(op.payload["gate_status"] == "needs_review" for op in ops)
