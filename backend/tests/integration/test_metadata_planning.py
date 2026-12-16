"""Integration tests for Planner metadata (NFO / poster / STRM) generation (M4 Task 2)."""

import asyncio
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from app.adapters.base import DirPage, EndpointCapabilities
from app.adapters.local import LocalEndpoint
from app.api.schemas import StrmOptionsDTO
from app.core.secrets import set_secret_key
from app.db.models import (
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
    TargetArtifact,
)
from app.db.session import Database
from app.domain.digests import canonical_text_digest
from app.domain.enums import MediaType
from app.domain.naming import DEFAULT_TEMPLATES
from app.domain.target import TargetContext, normalize_target_context
from app.domain.values import FileInfo
from app.pipeline import nfo as nfo_gen
from app.pipeline.planner import OperationDraft, PlanDraft, Planner
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.preflight import PreflightService
from app.pipeline.planning.snapshot import DirectorySnapshot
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


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _operation_directories(
    operations: list[OperationDraft], default_context: TargetContext
) -> dict[TargetContext, set[str]]:
    directories: dict[TargetContext, set[str]] = {}
    for operation in operations:
        payload = (
            operation.payload
            if isinstance(operation.payload, dict)
            else {}
        )
        target_context = normalize_target_context(
            payload.get("target"), default_context
        )
        target_path = operation.target_path
        if isinstance(target_path, str) and target_path:
            directory = (
                target_path
                if operation.kind == "mkdir"
                else _dirname(target_path)
            )
            directories.setdefault(target_context, set()).add(directory)
        if (
            operation.kind in ("rename", "move")
            and isinstance(operation.source_path, str)
            and operation.source_path
        ):
            raw_source = payload.get("source")
            if raw_source is None:
                raw_source = payload.get("target")
            source_context = normalize_target_context(
                raw_source, default_context
            )
            directories.setdefault(source_context, set()).add(
                _dirname(operation.source_path)
            )
    return directories


async def run_preflight(
    db,
    library: Library,
    endpoint: Endpoint,
    adapter,
    operations: list[OperationDraft],
) -> list[OperationDraft]:
    default_context = TargetContext(endpoint.id, library.root_path)
    resolver = EndpointResolver(db, endpoint, adapter)
    try:
        snapshot = await DirectorySnapshot.preload(
            resolver,
            _operation_directories(operations, default_context),
        )
        service = PreflightService(db, library, endpoint, resolver, snapshot)
        return await service.preflight(operations)
    finally:
        await resolver.close()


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
        "/泥面人 (2026)/poster.jpg": "https://img/poster.jpg",
        "/泥面人 (2026)/backdrop.jpg": "https://img/backdrop.jpg",
        "/泥面人 (2026)/fanart.jpg": "https://img/backdrop.jpg",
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
        "/Show/poster.jpg": "https://img/show.jpg",
        "/Show/backdrop.jpg": "https://img/backdrop.jpg",
        "/Show/fanart.jpg": "https://img/backdrop.jpg",
        "/Show/landscape.jpg": "https://img/landscape.jpg",
        "/Show/logo.png": "https://img/logo.png",
        "/Show/season01-poster.jpg": "https://img/season.jpg",
        "/Show/Season 01/Show - S01E01-thumb.jpg": "https://img/still.jpg",
    }


async def test_episode_nfo_uses_item_numbers_when_metadata_missing(
    database: Database, tmp_path: Path
) -> None:
    """Unscraped episodes must still carry season/episode (and a fallback title).

    Otherwise the written NFO has no ``<title>`` and Jellyfin falls back to the
    filename or the embedded track title.
    """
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
        metadata={"title": "Show"},
    )
    season = await add_item(
        database,
        library_id,
        kind="season",
        path="/Show/Season 01",
        season=1,
        parent_id=show,
        metadata={},
    )
    episode = await add_item(
        database,
        library_id,
        kind="episode",
        path="/Show/Season 01/old.mkv",
        title="Pilot",
        season=1,
        episode=1,
        parent_id=season,
        metadata={},
    )
    await add_file(database, episode, "/Show/Season 01/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.TV]
    )

    episode_nfo = ops_by_role(plan, "episode_nfo")
    assert len(episode_nfo) == 1
    content = episode_nfo[0].payload["content"]
    assert "<title>Pilot</title>" in content
    assert "<season>1</season>" in content
    assert "<episode>1</episode>" in content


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
    # The directory exists only for this item's metadata; attaching it to the
    # item keeps it in the item's review group instead of "未知条目".
    assert mirror_mkdirs[0].item_id == item_id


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

    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200
    ) -> DirPage:
        return DirPage(
            path=path, entries=(), page=page, page_size=page_size, total=0
        )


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
        assert [op.kind for op in metadata_ops] == ["write_text", "upload", "upload"]
        checked = await run_preflight(
            db, library, endpoint, adapter, metadata_ops
        )

        assert all(op.status == "pending" for op in checked)
        assert all(op.error is None for op in checked)

        rejected = await run_preflight(
            db,
            library,
            endpoint,
            ReadOnlyMetadataEndpoint(),
            metadata_ops,
        )

        assert [op.status for op in rejected] == ["failed", "failed", "failed"]
        assert [op.error for op in rejected] == [
            "端点不支持 write_text",
            "端点不支持 upload",
            "端点不支持 upload",
        ]


async def add_applied_write(
    database: Database,
    library_id: str,
    endpoint_id: str,
    target_path: str,
    content: str,
    *,
    mtime_ms: int | None = 1_700_000_000_000,
    size: int | None = None,
    source_url: str | None = None,
) -> None:
    """Record a previous applied write as a target artifact."""
    del library_id
    async with database.session_factory() as db:
        db.add(
            TargetArtifact(
                endpoint_id=endpoint_id,
                target_root="/Movies",
                path=target_path,
                content_sha256=canonical_text_digest(content),
                source_url=source_url,
                size=len(content.encode()) if size is None else size,
                mtime_ms=mtime_ms,
                last_op_id="op_history",
                last_changeset_id="cs_history",
            )
        )
        await db.commit()


async def test_preflight_write_text_skips_identical_target(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    content = "<movie />"
    write(media / "Movies" / "A" / "movie.nfo", content.encode())
    await add_applied_write(database, library_id, endpoint_id, "/A/movie.nfo", content)
    adapter = LocalEndpoint(endpoint_id, str(media), "/")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        metadata_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="movie_nfo",
            source_path=None,
            target_path="/A/movie.nfo",
            payload={"content": content},
        )
        [checked] = await run_preflight(
            db, library, endpoint, adapter, [metadata_op]
        )

        changed_op = replace(metadata_op, payload={"content": "<movie>changed</movie>"})
        [changed] = await run_preflight(
            db, library, endpoint, adapter, [changed_op]
        )

    assert checked.status == "skipped"
    assert checked.error is None
    assert changed.status == "pending"
    assert changed.error is None


async def test_preflight_write_text_ignores_dateadded_difference(
    database: Database, tmp_path: Path
) -> None:
    """Replanning must not rewrite an NFO whose only difference is ``dateadded``.

    ``dateadded`` is stamped with the generation time, so a byte comparison
    always differs on replan and every NFO would be written again.
    """
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    metadata = {"title": "A", "year": 2020, "overview": "plot"}
    existing = nfo_gen.movie_nfo(metadata, now=datetime(2020, 1, 1, 0, 0, 0))
    planned = nfo_gen.movie_nfo(metadata, now=datetime(2026, 1, 1, 0, 0, 0))
    assert existing != planned
    write(media / "Movies" / "A" / "movie.nfo", existing.encode())
    await add_applied_write(
        database, library_id, endpoint_id, "/A/movie.nfo", existing
    )
    adapter = LocalEndpoint(endpoint_id, str(media), "/")

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        metadata_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="movie_nfo",
            source_path=None,
            target_path="/A/movie.nfo",
            payload={"content": planned},
        )
        [checked] = await run_preflight(
            db, library, endpoint, adapter, [metadata_op]
        )

    assert checked.status == "skipped"


class MetadataTargetEndpoint:
    """Remote metadata target that must never be downloaded during preflight."""

    endpoint_id = "ep-source"

    def __init__(
        self,
        *,
        size: int = 100,
        mtime_ms: int | None = 1_700_000_000_000,
        paths: tuple[str, ...] = ("/Movies/A/movie.nfo",),
    ) -> None:
        self.size = size
        self.mtime_ms = mtime_ms
        self.paths = paths

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        return EndpointCapabilities(
            list=True,
            stat=True,
            mkdir=True,
            rename=True,
            move=True,
            upload=True,
            write_text=True,
            delete=True,
            hash=False,
            playback_url=False,
            driver="openlist",
        )

    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200
    ) -> DirPage:
        entries = tuple(
            FileInfo(
                path=file_path,
                size=self.size,
                mtime_ms=self.mtime_ms,
                is_dir=False,
            )
            for file_path in self.paths
            if _dirname(file_path) == path
        )
        start = (page - 1) * page_size
        return DirPage(
            path=path,
            entries=entries[start : start + page_size],
            page=page,
            page_size=page_size,
            total=len(entries),
        )

    async def stat(self, path: str) -> FileInfo:
        return FileInfo(path=path, size=self.size, mtime_ms=self.mtime_ms)

    async def read_bytes(self, path: str, limit: int) -> bytes:
        raise AssertionError("preflight must not download target contents")


class MissingTargetEndpoint(MetadataTargetEndpoint):
    def __init__(self) -> None:
        super().__init__(paths=())

    async def stat(self, path: str) -> FileInfo | None:
        return None


async def test_preflight_write_text_without_history_stays_pending(
    database: Database, tmp_path: Path
) -> None:
    """No apply history means no content comparison and no download."""
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        metadata_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="movie_nfo",
            source_path=None,
            target_path="/A/movie.nfo",
            payload={"content": "<movie />"},
        )
        [checked] = await run_preflight(
            db, library, endpoint, MetadataTargetEndpoint(), [metadata_op]
        )

    assert checked.status == "pending"
    assert checked.error is None


async def test_preflight_write_text_skips_unchanged_applied_content(
    database: Database, tmp_path: Path
) -> None:
    """Skip a write only when the artifact matches and the target is untouched.

    The comparison uses the recorded target artifact plus the observed target
    size/mtime, so no target file is downloaded.
    """
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    content = "<movie />"
    encoded = content.encode()
    await add_applied_write(
        database,
        library_id,
        endpoint_id,
        "/A/movie.nfo",
        content,
        size=len(encoded),
        mtime_ms=1_700_000_000_000,
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        metadata_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="movie_nfo",
            source_path=None,
            target_path="/A/movie.nfo",
            payload={"content": content},
        )

        unchanged = await run_preflight(
            db,
            library,
            endpoint,
            MetadataTargetEndpoint(size=len(encoded)),
            [metadata_op],
        )
        [skipped] = unchanged

        resized = await run_preflight(
            db,
            library,
            endpoint,
            MetadataTargetEndpoint(size=len(encoded) + 1),
            [metadata_op],
        )
        [rewritten] = resized

        touched = await run_preflight(
            db,
            library,
            endpoint,
            MetadataTargetEndpoint(
                size=len(encoded), mtime_ms=1_700_000_001_000
            ),
            [metadata_op],
        )
        [retouched] = touched

    assert skipped.status == "skipped"
    assert rewritten.status == "pending"
    assert retouched.status == "pending"


async def test_preflight_missing_strm_stays_pending(
    database: Database, tmp_path: Path
) -> None:
    """A STRM target that does not exist yet is still planned."""
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        strm_op = OperationDraft(
            kind="write_text",
            item_id=None,
            role="strm",
            source_path=None,
            target_path="/A/A.strm",
            payload={
                "content": "/api/stream/ep_source/A/old.mkv",
                "url_strategy": "direct",
            },
        )
        [checked] = await run_preflight(
            db, library, endpoint, MissingTargetEndpoint(), [strm_op]
        )

    assert checked.status == "pending"


async def test_preflight_skips_existing_strm_regardless_of_strategy(
    database: Database, tmp_path: Path
) -> None:
    """An existing STRM is never rewritten.

    Resolver tokens are re-encrypted with a new IV on every plan, so byte
    comparison alone would queue the same STRM for writing on every run. The
    file itself is authoritative once it exists.
    """
    media = tmp_path / "media"
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        for strategy in ("resolver", "direct"):
            strm_op = OperationDraft(
                kind="write_text",
                item_id=None,
                role="strm",
                source_path=None,
                target_path="/A/A.strm",
                payload={
                    "content": "/api/stream/ep_source/A/old.mkv",
                    "url_strategy": strategy,
                },
            )
            [checked] = await run_preflight(
                db,
                library,
                endpoint,
                MetadataTargetEndpoint(paths=("/Movies/A/A.strm",)),
                [strm_op],
            )
            assert checked.status == "skipped"


async def test_preflight_skips_upload_applied_with_same_source(
    database: Database, tmp_path: Path
) -> None:
    """An already uploaded image is a no-op when its provider URL is unchanged."""
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "A (2020)" / "folder.jpg", b"poster")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={"metadata_target": "source"},
    )
    poster_url = "https://img/poster.jpg"
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={
            "title": "A",
            "year": 2020,
            "poster_url": poster_url,
            "backdrop_url": "https://img/backdrop.jpg",
        },
    )
    await add_file(database, item_id, "/A/old.mkv")

    await add_applied_write(
        database,
        library_id,
        endpoint_id,
        "/A (2020)/folder.jpg",
        "poster",
        source_url=poster_url,
    )

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        checked = await run_preflight(
            db, library, endpoint, adapter, plan.operations
        )

    uploads = {
        op.target_path: op.status for op in checked if op.kind == "upload"
    }
    assert uploads == {
        "/A (2020)/folder.jpg": "skipped",
        "/A (2020)/poster.jpg": "pending",
        "/A (2020)/backdrop.jpg": "pending",
        "/A (2020)/fanart.jpg": "pending",
    }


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

    # The source NFO was written by a previous apply; the mirror has none.
    nfo_path = media / "Movies" / "A (2020)" / "movie.nfo"
    existing = nfo_gen.movie_nfo(metadata)
    write(nfo_path, existing.encode())
    await add_applied_write(
        database, library_id, endpoint_id, "/A (2020)/movie.nfo", existing
    )

    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = LocalEndpoint(endpoint.id, endpoint.base_url or "", endpoint.root_path)
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        plan = await planner.plan(None)
        checked = await run_preflight(
            db, library, endpoint, adapter, plan.operations
        )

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


async def test_metadata_both_without_mirror_writes_to_strm_targets(
    database: Database, tmp_path: Path
) -> None:
    """A STRM-only mirror should also receive NFO and images.

    ``metadata_target=both`` with no explicit ``mirror`` used to write metadata
    only to the source directory, so an Emby library pointed at the STRM mirror
    saw STRM files without NFO/poster. The STRM targets act as the natural
    mirror fallback.
    """
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database,
        media,
        root_path="/Movies",
        media_type="movie",
        strm_options={
            "metadata_target": "both",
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
        metadata={
            "title": "A",
            "year": 2020,
            "poster_url": "https://img/poster.jpg",
        },
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    nfo_targets = {
        (op.payload["target"]["endpoint_id"], op.payload["target"]["root_path"])
        for op in ops_by_role(plan, "movie_nfo")
    }
    assert nfo_targets == {
        (endpoint_id, "/Movies"),
        ("ep_strm", "/STRM/Movies"),
    }

    poster_targets = {
        (op.payload["target"]["endpoint_id"], op.payload["target"]["root_path"])
        for op in plan.operations
        if op.role == "poster"
    }
    assert poster_targets == {
        (endpoint_id, "/Movies"),
        ("ep_strm", "/STRM/Movies"),
    }


async def test_metadata_fallback_deduplicates_strm_target_equal_to_source(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {
            "metadata_target": "both",
            "strm_targets": [{"endpoint_id": endpoint_id, "root_path": "/Movies"}],
            "url_strategy": "direct",
        }
        await db.commit()
    item_id = await add_item(
        database,
        library_id,
        kind="movie",
        path="/A",
        title="A",
        year=2020,
        metadata={
            "title": "A",
            "year": 2020,
            "poster_url": "https://img/poster.jpg",
        },
    )
    await add_file(database, item_id, "/A/old.mkv")

    plan = await run_plan(
        database, library_id, endpoint_id, DEFAULT_TEMPLATES[MediaType.MOVIE]
    )

    assert len(ops_by_role(plan, "movie_nfo")) == 1
    assert {
        op.target_path for op in plan.operations if op.role == "poster"
    } == {"/A (2020)/folder.jpg", "/A (2020)/poster.jpg"}


class SlowListingEndpoint:
    endpoint_id = "ep-source"

    def __init__(self) -> None:
        self.active = 0
        self.max_active = 0

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        return EndpointCapabilities(
            list=True,
            stat=True,
            mkdir=True,
            rename=True,
            move=True,
            upload=True,
            write_text=True,
            delete=True,
            hash=True,
            playback_url=False,
            driver="local",
        )

    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200
    ) -> DirPage:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)
            return DirPage(
                path=path, entries=(), page=page, page_size=page_size, total=0
            )
        finally:
            self.active -= 1

    async def stat(self, path: str):
        raise AssertionError("preflight must use the preloaded snapshot")


async def test_preflight_checks_reads_concurrently(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    media.mkdir()
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = SlowListingEndpoint()
        operations = [
            OperationDraft(
                kind="write_text",
                item_id=None,
                role="nfo",
                source_path=None,
                target_path=f"/A/{index}/{index}.nfo",
                payload={"content": "<movie/>"},
            )
            for index in range(12)
        ]

        checked = await run_preflight(
            db, library, endpoint, adapter, operations
        )

    assert all(op.status == "pending" for op in checked)
    assert 2 <= adapter.max_active <= 8


class ListingEndpoint:
    endpoint_id = "ep-source"

    def __init__(self, directories: dict[str, set[str]]) -> None:
        self.directories = directories
        self.list_calls = 0
        self.stat_calls = 0

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        del refresh
        return EndpointCapabilities(
            list=True,
            stat=True,
            mkdir=True,
            rename=True,
            move=True,
            upload=True,
            write_text=True,
            delete=True,
            hash=True,
            playback_url=False,
            driver="local",
        )

    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200
    ) -> DirPage:
        self.list_calls += 1
        names = sorted(self.directories.get(path, set()))
        start = (page - 1) * page_size
        entries = tuple(
            FileInfo(path=f"{path}/{name}", size=1, mtime_ms=0, is_dir=False)
            for name in names[start : start + page_size]
        )
        return DirPage(
            path=path,
            entries=entries,
            page=page,
            page_size=page_size,
            total=len(names),
        )

    async def stat(self, path: str):
        self.stat_calls += 1
        return None


async def test_target_exists_lists_each_directory_once(
    database: Database, tmp_path: Path
) -> None:
    from app.domain.target import TargetContext, TargetKey
    from app.pipeline.planning.endpoints import EndpointResolver
    from app.pipeline.planning.naming import _resolve_target
    from app.pipeline.planning.snapshot import DirectorySnapshot

    media = tmp_path / "media"
    media.mkdir()
    library_id, endpoint_id = await seed(
        database, media, root_path="/Movies", media_type="movie"
    )
    adapter = ListingEndpoint({"/Movies/A": {"a.mkv"}})
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        context = TargetContext(endpoint.id, library.root_path)
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(resolver, {context: {"/A"}})
        reserved: set[TargetKey] = set()

        first = _resolve_target("/src/a.mkv", "/A/a.mkv", context, snapshot, reserved)
        second = _resolve_target("/src/b.mkv", "/A/b.mkv", context, snapshot, reserved)

    assert first.path == "/A/a (1).mkv"
    assert second.path == "/A/b.mkv"
    assert adapter.list_calls == 1
    assert adapter.stat_calls == 0
