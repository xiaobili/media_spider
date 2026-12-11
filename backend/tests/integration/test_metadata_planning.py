"""Integration tests for Planner metadata (NFO / poster / STRM) generation (M4 Task 2)."""

from dataclasses import replace
from pathlib import Path

import pytest
from app.adapters.base import EndpointCapabilities
from app.adapters.local import LocalEndpoint
from app.api.schemas import StrmOptionsDTO
from app.core.secrets import set_secret_key
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.domain.enums import MediaType
from app.domain.naming import DEFAULT_TEMPLATES
from app.pipeline import nfo as nfo_gen
from app.pipeline.planner import OperationDraft, PlanDraft, Planner
from app.services import playback_service


@pytest.fixture(autouse=True)
def _secret() -> None:
    set_secret_key("metadata-planning-secret")
    yield
    set_secret_key(None)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'metadata.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes = b"x", mtime_ms: int = 1_700_000_000_000) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed(
    database: Database,
    media: Path,
    *,
    root_path: str,
    media_type: str,
    strm_options: dict | None = None,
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
            strm_options_json=strm_options or {},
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


def ops_by_role(plan: PlanDraft, role: str) -> list:
    return [op for op in plan.operations if op.role == role]


async def test_movie_metadata_source_writes_nfo_and_poster(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/泥面人",
        title="泥面人",
        year=2026,
        metadata={
            "title": "泥面人",
            "year": 2026,
            "overview": "A plot.",
            "poster_url": "https://img/poster.jpg",
            "backdrop_url": "https://img/backdrop.jpg",
            "landscape_url": "https://img/landscape.jpg",
            "logo_url": "https://img/logo.png",
        },
    )
    await add_file(database, item_id, "/泥面人/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    nfo_ops = ops_by_role(plan, "movie_nfo")
    assert len(nfo_ops) == 1
    nfo = nfo_ops[0]
    assert nfo.kind == "write_text"
    assert nfo.target_path == "/泥面人 (2026)/movie.nfo"
    assert "<movie>" in nfo.payload["content"]
    assert "<title>泥面人</title>" in nfo.payload["content"]
    assert nfo.payload["target"]["endpoint_id"] == endpoint_id
    assert nfo.payload["target"]["root_path"] == "/Movies"

    uploads = {
        op.target_path: op.payload["source_url"]
        for op in plan.operations
        if op.kind == "upload"
    }
    assert uploads == {
        "/泥面人 (2026)/folder.jpg": "https://img/poster.jpg",
        "/泥面人 (2026)/backdrop.jpg": "https://img/backdrop.jpg",
        "/泥面人 (2026)/landscape.jpg": "https://img/landscape.jpg",
        "/泥面人 (2026)/logo.png": "https://img/logo.png",
    }
    assert "<art>" not in nfo.payload["content"]


async def test_no_metadata_options_produces_no_metadata_ops(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "poster_url": "https://img/p.jpg"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert not [op for op in plan.operations if op.kind == "write_text"]
    assert not [op for op in plan.operations if op.kind == "upload"]


def test_metadata_generation_is_disabled_by_default() -> None:
    options = StrmOptionsDTO()

    assert options.metadata_target is None


async def test_default_dto_options_produce_no_metadata_or_extra_mkdir(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options=StrmOptionsDTO().model_dump(),
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "poster_url": "https://img/p.jpg"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert [op.kind for op in plan.operations] == ["mkdir", "move"]


async def test_no_poster_url_produces_no_upload(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert not [op for op in plan.operations if op.kind == "upload"]


async def test_tv_metadata_generates_all_nfo_kinds(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "Season 01" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/TV",
        media_type="tv",
        strm_options={"metadata_target": "source"},
    )
    show = await add_item(
        database,
        library_id,
        kind="tv",
        path="/Show",
        title="Show",
        year=2023,
        metadata={
            "title": "Show",
            "year": 2023,
            "poster_url": "https://img/show.jpg",
            "backdrop_url": "https://img/backdrop.jpg",
            "landscape_url": "https://img/landscape.jpg",
            "logo_url": "https://img/logo.png",
        },
    )
    season = await add_item(
        database,
        library_id,
        kind="season",
        path="/Show/Season 01",
        season=1,
        parent_id=show,
        metadata={
            "season": 1,
            "title": "第 1 季",
            "overview": "季简介",
            "poster_url": "https://img/season.jpg",
        },
    )
    episode = await add_item(
        database,
        library_id,
        kind="episode",
        path="/Show/Season 01/old.mkv",
        season=1,
        episode=1,
        parent_id=season,
        metadata={
            "title": "Pilot",
            "season": 1,
            "episode": 1,
            "still_url": "https://img/still.jpg",
        },
    )
    await add_file(database, episode, "/Show/Season 01/old.mkv")

    plan = await run_plan(database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.TV])

    tvshow = ops_by_role(plan, "tvshow_nfo")
    assert len(tvshow) == 1
    assert tvshow[0].target_path == "/Show/tvshow.nfo"
    assert "<showtitle>" not in tvshow[0].payload["content"]
    assert "<art>" not in tvshow[0].payload["content"]

    season_nfo = [
        op
        for op in plan.operations
        if op.role == "nfo" and op.target_path and op.target_path.endswith("season.nfo")
    ]
    assert len(season_nfo) == 1
    assert season_nfo[0].target_path == "/Show/Season 01/season.nfo"
    season_content = season_nfo[0].payload["content"]
    assert "<title>第 1 季</title>" in season_content
    assert "<plot>季简介</plot>" in season_content
    assert "<art>" not in season_content

    episode_nfo = ops_by_role(plan, "episode_nfo")
    assert len(episode_nfo) == 1
    assert episode_nfo[0].target_path == "/Show/Season 01/Show - S01E01.nfo"
    episode_content = episode_nfo[0].payload["content"]
    assert "<episodedetails>" in episode_content
    assert "<title>Pilot</title>" in episode_content
    assert "<showtitle>Show</showtitle>" in episode_content
    assert "<art>" not in episode_content

    uploads = {
        op.target_path: op.payload["source_url"]
        for op in plan.operations
        if op.kind == "upload"
    }
    assert uploads == {
        "/Show/folder.jpg": "https://img/show.jpg",
        "/Show/backdrop.jpg": "https://img/backdrop.jpg",
        "/Show/landscape.jpg": "https://img/landscape.jpg",
        "/Show/logo.png": "https://img/logo.png",
        "/Show/season01-poster.jpg": "https://img/season.jpg",
        "/Show/Season 01/Show - S01E01-thumb.jpg": "https://img/still.jpg",
    }


async def test_metadata_target_mirror_uses_mirror_endpoint(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "metadata_target": "mirror",
            "mirror": {"endpoint_id": "ep_mirror", "root_path": "/Mirror/Movies"},
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020, "poster_url": "https://img/p.jpg"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    nfo_ops = ops_by_role(plan, "movie_nfo")
    assert len(nfo_ops) == 1
    nfo = nfo_ops[0]
    # path is the logical path within the mirror root
    assert nfo.target_path == "/A (2020)/movie.nfo"
    assert nfo.payload["target"]["endpoint_id"] == "ep_mirror"
    assert nfo.payload["target"]["root_path"] == "/Mirror/Movies"


async def test_metadata_target_both_duplicates_operations(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "metadata_target": "both",
            "mirror": {"endpoint_id": "ep_mirror", "root_path": "/Mirror/Movies"},
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    nfo_ops = ops_by_role(plan, "movie_nfo")
    assert len(nfo_ops) == 2
    endpoints = {op.payload["target"]["endpoint_id"] for op in nfo_ops}
    assert endpoints == {endpoint_id, "ep_mirror"}


async def test_strm_targets_generate_strm_write_text(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "strm_targets": [{"endpoint_id": "ep_strm", "root_path": "/STRM/Movies"}],
            "url_strategy": "resolver",
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    strm_ops = ops_by_role(plan, "strm")
    assert len(strm_ops) == 1
    strm = strm_ops[0]
    assert strm.kind == "write_text"
    assert strm.target_path == "/A (2020)/A (2020).strm"
    assert strm.payload["target"]["endpoint_id"] == "ep_strm"
    assert strm.payload["target"]["root_path"] == "/STRM/Movies"
    assert strm.payload["content"].endswith("\n")
    reference = strm.payload["content"].strip()
    assert reference.startswith("/api/stream/")
    claims = playback_service.verify_token(reference.removeprefix("/api/stream/"))
    assert claims.endpoint_id == endpoint_id
    assert claims.logical_path == "/Movies/A (2020)/A (2020).mkv"
    assert any("PUBLIC_BASE_URL" in warning for warning in plan.warnings)


async def test_strm_direct_strategy_marks_payload(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "strm_targets": [{"endpoint_id": "ep_strm", "root_path": "/STRM/Movies"}],
            "url_strategy": "direct",
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    strm_ops = ops_by_role(plan, "strm")
    assert len(strm_ops) == 1
    assert strm_ops[0].payload["url_strategy"] == "direct"


async def test_metadata_target_dirs_get_deduped_mkdir(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "metadata_target": "mirror",
            "mirror": {"endpoint_id": "ep_mirror", "root_path": "/Mirror/Movies"},
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    # mirror target dir should get a mkdir carrying the mirror endpoint context
    mirror_mkdirs = [
        op
        for op in plan.operations
        if op.kind == "mkdir"
        and op.payload["target"]["endpoint_id"] == "ep_mirror"
        and op.target_path == "/A (2020)"
    ]
    assert len(mirror_mkdirs) == 1


class ReadOnlyMetadataEndpoint:
    """Source capabilities do not include metadata writes."""

    endpoint_id = "ep-source"

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        return EndpointCapabilities(
            list=True,
            stat=True,
            mkdir=True,
            rename=True,
            move=True,
            upload=False,
            write_text=False,
            delete=False,
            hash=True,
            playback_url=False,
            driver="local",
        )

    async def stat(self, path: str):
        raise AssertionError("metadata preflight must not inspect the source adapter")


async def test_preflight_metadata_checks_target_capabilities(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "poster_url": "https://img/p.jpg"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        plan = await planner.plan(None)
        metadata_ops = [op for op in plan.operations if op.kind in {"write_text", "upload"}]
        assert [op.kind for op in metadata_ops] == ["write_text", "upload"]
        checked = await planner.preflight(metadata_ops)

        assert all(op.status == "pending" for op in checked)
        assert all(op.error is None for op in checked)

        read_only = Planner(
            db,
            library,
            endpoint,
            ReadOnlyMetadataEndpoint(),
            DEFAULT_TEMPLATES[MediaType.MOVIE],
        )
        rejected = await read_only.preflight(metadata_ops)

        assert [op.status for op in rejected] == ["failed", "failed"]
        assert [op.error for op in rejected] == [
            "端点不支持 write_text",
            "端点不支持 upload",
        ]


async def test_preflight_write_text_skips_identical_target(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    content = "<movie />"
    write(media / "Movies" / "A" / "movie.nfo", content.encode())
    adapter = LocalEndpoint(endpoint_id, str(media), "/")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE])
        metadata_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="movie_nfo",
            source_path=None,
            target_path="/A/movie.nfo",
            payload={"content": content},
        )
        [checked] = await planner.preflight([metadata_op])

        changed_op = replace(metadata_op, payload={"content": "<movie>changed</movie>"})
        [changed] = await planner.preflight([changed_op])

    assert checked.status == "skipped"
    assert checked.error is None
    assert changed.status == "pending"
    assert changed.error is None


async def add_endpoint(
    database: Database, media: Path, *, name: str, root_path: str = "/"
) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=name, kind="local", base_url=str(media), root_path=root_path
        )
        db.add(endpoint)
        await db.commit()
        return endpoint.id


async def test_nfo_style_kodi_minimal_falls_back(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.scan_options_json = {"nfo_style": "kodi_minimal"}
        await db.commit()
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020, "overview": "plot"},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    [nfo] = ops_by_role(plan, "movie_nfo")
    content = nfo.payload["content"]
    assert "<dateadded>" not in content
    assert "<lockdata>" not in content
    assert "<title>A</title>" in content
    assert "<plot>plot</plot>" in content


async def test_preflight_checks_foreign_target_not_source(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror = tmp_path / "mirror"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    mirror_id = await add_endpoint(database, mirror, name="mirror")
    metadata = {"title": "A", "year": 2020}
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {
            "metadata_target": "both",
            "mirror": {"endpoint_id": mirror_id, "root_path": "/Mirror/Movies"},
        }
        await db.commit()
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata=metadata,
    )
    await add_file(database, item_id, "/A/old.mkv", size=1)

    # The source already holds an identical NFO; the mirror does not.
    nfo_path = media / "Movies" / "A (2020)" / "movie.nfo"
    nfo_path.parent.mkdir(parents=True, exist_ok=True)
    nfo_path.write_text(nfo_gen.movie_nfo(metadata), encoding="utf-8")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        plan = await planner.plan(None)
        checked = await planner.preflight(plan.operations)

    nfo_ops = [op for op in checked if op.role == "movie_nfo"]
    by_endpoint = {
        op.payload["target"]["endpoint_id"]: op for op in nfo_ops
    }
    assert by_endpoint[endpoint_id].status == "skipped"
    assert by_endpoint[mirror_id].status == "pending"
    assert by_endpoint[mirror_id].error is None


async def test_strm_resolver_uses_public_base_url(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "strm_targets": [{"endpoint_id": "ep_strm", "root_path": "/STRM/Movies"}],
            "url_strategy": "resolver",
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(
            db,
            library,
            endpoint,
            adapter,
            DEFAULT_TEMPLATES[MediaType.MOVIE],
            public_base_url="https://media.example",
        )
        plan = await planner.plan(None)

    content = ops_by_role(plan, "strm")[0].payload["content"].strip()
    assert content.startswith("https://media.example/api/stream/")
    assert not any("PUBLIC_BASE_URL" in warning for warning in plan.warnings)


async def test_conflict_suffix_is_reflected_in_strm_and_token(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "A (2020)" / "A (2020).mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "strm_targets": [{"endpoint_id": "ep_strm", "root_path": "/STRM/Movies"}],
            "url_strategy": "resolver",
        },
    )
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={"title": "A", "year": 2020},
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    strm = ops_by_role(plan, "strm")[0]
    assert strm.target_path == "/A (2020)/A (2020) (1).strm"
    reference = strm.payload["content"].strip()
    claims = playback_service.verify_token(
        reference.removeprefix("/api/stream/")
    )
    assert claims.logical_path == "/Movies/A (2020)/A (2020) (1).mkv"
