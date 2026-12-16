"""Unit tests for planner stages: naming, metadata, directories and orchestration."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from pathlib import Path

import pytest
from app.adapters.base import DirPage, EndpointCapabilities
from app.core.errors import AppError
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.domain.digests import canonical_text_digest
from app.domain.enums import MediaType
from app.domain.naming import DEFAULT_TEMPLATES
from app.domain.target import TargetContext, TargetKey
from app.domain.values import FileInfo
from app.pipeline.planning.directories import plan_directory_operations
from app.pipeline.planning.ledger import TargetLedger
from app.pipeline.planning.metadata import plan_metadata_operations
from app.pipeline.planning.models import OperationDraft, PlanDraft
from app.pipeline.planning.naming import (
    NamedPlan,
    PlanInputs,
    plan_named_operations,
)
from app.pipeline.planning.planner import Planner
from app.pipeline.planning.snapshot import DirectorySnapshot


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'stages.db'}")
    await database.create_all()
    yield database
    await database.dispose()


class CountingAdapter:
    """Fake default endpoint adapter that records directory listings."""

    def __init__(
        self,
        *,
        directories: dict[str, list[FileInfo]] | None = None,
        missing: set[str] | None = None,
        errors: dict[str, Exception] | None = None,
    ) -> None:
        self.endpoint_id = "ep-default"
        self.directories = directories or {}
        self.missing = missing or set()
        self.errors = errors or {}
        self.list_calls: list[tuple[str, int]] = []
        self.stat_calls: list[str] = []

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
            driver="fake",
        )

    async def list_dir(
        self,
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> DirPage:
        del refresh
        self.list_calls.append((path, page))
        error = self.errors.get(path)
        if error is not None:
            raise error
        if path in self.missing or path not in self.directories:
            raise FileNotFoundError(path)
        entries = self.directories[path]
        start = (page - 1) * page_size
        return DirPage(
            path=path,
            entries=tuple(entries[start : start + page_size]),
            page=page,
            page_size=page_size,
            total=len(entries),
        )

    async def stat(self, path: str) -> FileInfo | None:
        self.stat_calls.append(path)
        return None

    async def aclose(self) -> None:
        return None


class FakeSnapshot:
    """Minimal snapshot double for synchronous stage unit tests."""

    def __init__(self, exists: Mapping[str, bool | None]) -> None:
        self._exists = exists
        self.calls: list[str] = []

    def exists(self, context: TargetContext, path: str) -> bool | None:
        del context
        self.calls.append(path)
        return self._exists.get(path, False)


def _file_entry(path: str, *, is_dir: bool = False) -> FileInfo:
    return FileInfo(path=path, size=1, mtime_ms=0, is_dir=is_dir)


async def seed_library(
    database: Database,
    *,
    root_path: str = "/TV",
    media_type: str = "tv",
    strm_options: dict | None = None,
) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            id="ep-default",
            name=f"ep-{media_type}",
            kind="local",
            base_url="/media",
            root_path="/",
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
) -> str:
    async with database.session_factory() as db:
        media_file = MediaFile(
            item_id=item_id,
            path=path,
            role=role,
            size=5,
            mtime_ms=1_700_000_000_000,
            last_seen_at="2026-01-01T00:00:00.000Z",
        )
        db.add(media_file)
        await db.commit()
        return media_file.id


async def test_two_items_same_target_dir_list_directory_once(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(database)
    show = await add_item(
        database,
        library_id,
        kind="tv",
        path="/Show",
        title="Show",
        year=2023,
        metadata={"title": "Show", "year": 2023},
    )
    for index in (1, 2):
        episode = await add_item(
            database,
            library_id,
            kind="episode",
            path=f"/Show/e0{index}.mkv",
            title="Show",
            season=1,
            episode=index,
            parent_id=show,
            metadata={"title": "Show"},
        )
        await add_file(database, episode, f"/Show/e0{index}.mkv")

    adapter = CountingAdapter(
        directories={
            "/TV/Show": [
                _file_entry("/TV/Show/e01.mkv"),
                _file_entry("/TV/Show/e02.mkv"),
            ]
        }
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db,
            library,
            endpoint,
            adapter,
            DEFAULT_TEMPLATES[MediaType.TV],
        )
        draft = await planner.plan(None)

    assert adapter.list_calls.count(("/TV/Show", 1)) == 1
    assert all(op.target_path is not None for op in draft.operations)
    assert len([op for op in draft.operations if op.kind == "move"]) == 2


async def test_metadata_shared_targets_are_merged_by_ledger(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(
        database, strm_options={"metadata_target": "source"}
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
        },
    )
    season = await add_item(
        database,
        library_id,
        kind="season",
        path="/Show/Season 01",
        season=1,
        parent_id=show,
        metadata={"season": 1, "poster_url": "https://img/season.jpg"},
    )
    for index in (1, 2):
        episode = await add_item(
            database,
            library_id,
            kind="episode",
            path=f"/Show/Season 01/e0{index}.mkv",
            title="Show",
            season=1,
            episode=index,
            parent_id=season,
            metadata={"title": f"Episode {index}", "season": 1, "episode": index},
        )
        await add_file(database, episode, f"/Show/Season 01/e0{index}.mkv")

    adapter = CountingAdapter(
        directories={
            "/TV/Show": [],
            "/TV/Show/Season 01": [],
        }
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db,
            library,
            endpoint,
            adapter,
            DEFAULT_TEMPLATES[MediaType.TV],
        )
        draft = await planner.plan(None)

    kinds = Counter((op.kind, op.target_path) for op in draft.operations)
    assert max(kinds.values()) == 1
    tvshow_ops = [op for op in draft.operations if op.role == "tvshow_nfo"]
    assert len(tvshow_ops) == 1
    assert tvshow_ops[0].item_id == show
    folder_ops = [
        op for op in draft.operations if op.target_path == "/Show/folder.jpg"
    ]
    assert len(folder_ops) == 1
    assert folder_ops[0].item_id == show
    # Duplicate shared tvshow/folder/season metadata was merged by the ledger.
    assert draft.skipped_noop >= 4


def _movie_models(
    *,
    item_id: str = "item-movie",
    file_path: str = "/A/old.mkv",
    file_id: str = "file-1",
    title: str = "A",
    year: int = 2020,
    root_path: str = "/Movies",
) -> tuple[Endpoint, Library, MediaItem, MediaFile, PlanInputs]:
    endpoint = Endpoint(
        id="ep-default", name="ep", kind="local", base_url="/media", root_path="/"
    )
    library = Library(
        id="lib",
        name="lib",
        endpoint_id=endpoint.id,
        root_path=root_path,
        media_type="movie",
        scan_options_json={},
        strm_options_json={},
    )
    item = MediaItem(
        id=item_id,
        library_id=library.id,
        parent_id=None,
        kind="movie",
        source_path="/A",
        parsed_title=title,
        year=year,
        season=None,
        episode_start=None,
        episode_end=None,
        status="matched",
        confidence=90,
        metadata_json={"title": title, "year": year},
    )
    media_file = MediaFile(
        id=file_id,
        item_id=item.id,
        path=file_path,
        role="video",
        size=5,
        mtime_ms=1_700_000_000_000,
    )
    inputs = PlanInputs(
        library=library,
        endpoint=endpoint,
        template=DEFAULT_TEMPLATES[MediaType.MOVIE],
        public_base_url=None,
        items=[item],
        files_by_item={item.id: [media_file]},
        by_id={item.id: item},
        by_parent={},
    )
    return endpoint, library, item, media_file, inputs


def test_plan_named_operations_resolves_conflicts_and_targets_payload() -> None:
    endpoint, library, item, media_file, inputs = _movie_models()
    default_context = TargetContext(endpoint.id, library.root_path)
    snapshot = FakeSnapshot(
        {
            "/A (2020)/A (2020).mkv": True,
            "/A (2020)/A (2020) (1).mkv": False,
        }
    )
    ledger = TargetLedger(default_context=default_context)

    named = plan_named_operations(inputs, snapshot, ledger, default_context)

    assert named.top_item_ids == [item.id]
    assert named.leaf_item_ids == [item.id]
    assert named.skipped_noop == 0
    assert len(named.operations) == 1
    operation = named.operations[0]
    assert operation.kind == "move"
    assert operation.target_path == "/A (2020)/A (2020) (1).mkv"
    assert operation.source_path == media_file.path
    assert operation.payload["target"] == {
        "endpoint_id": endpoint.id,
        "root_path": "/Movies",
    }
    assert operation.payload["source"] == {
        "endpoint_id": endpoint.id,
        "root_path": "/Movies",
    }
    owner_key = TargetKey.build(default_context, "/A (2020)")
    assert named.dir_owner == {owner_key: item.id}
    assert ledger.operations() == [operation]


def test_plan_named_operations_marks_unavailable_directory_failed() -> None:
    endpoint, library, _item, _media_file, inputs = _movie_models()
    default_context = TargetContext(endpoint.id, library.root_path)
    snapshot = FakeSnapshot({"/A (2020)/A (2020).mkv": None})
    ledger = TargetLedger(default_context=default_context)

    named = plan_named_operations(inputs, snapshot, ledger, default_context)

    assert len(named.operations) == 1
    operation = named.operations[0]
    assert operation.status == "failed"
    assert operation.error is not None and "目录不可用" in operation.error
    assert operation.target_path is not None
    assert ledger.operations() == []


def test_plan_metadata_operations_conflict_marks_failed_and_sets_digest() -> None:
    endpoint = Endpoint(
        id="ep-default", name="ep", kind="local", base_url="/media", root_path="/"
    )
    library = Library(
        id="lib",
        name="lib",
        endpoint_id=endpoint.id,
        root_path="/Movies",
        media_type="movie",
        scan_options_json={},
        strm_options_json={"metadata_target": "source"},
    )
    first = MediaItem(
        id="item-a",
        library_id=library.id,
        parent_id=None,
        kind="movie",
        source_path="/A",
        parsed_title="A",
        year=2020,
        season=None,
        episode_start=None,
        episode_end=None,
        status="matched",
        confidence=90,
        metadata_json={"title": "A", "year": 2020, "overview": "first"},
    )
    second = MediaItem(
        id="item-b",
        library_id=library.id,
        parent_id=None,
        kind="movie",
        source_path="/B",
        parsed_title="A",
        year=2020,
        season=None,
        episode_start=None,
        episode_end=None,
        status="matched",
        confidence=90,
        metadata_json={"title": "A", "year": 2020, "overview": "second"},
    )
    first_file = MediaFile(
        id="file-a",
        item_id=first.id,
        path="/B/old.mkv",
        role="video",
        size=5,
        mtime_ms=1,
    )
    inputs = PlanInputs(
        library=library,
        endpoint=endpoint,
        template=DEFAULT_TEMPLATES[MediaType.MOVIE],
        public_base_url=None,
        items=[first, second],
        files_by_item={first.id: [first_file]},
        by_id={first.id: first, second.id: second},
        by_parent={},
    )
    default_context = TargetContext(endpoint.id, library.root_path)
    named = NamedPlan(
        leaf_records=[
            (first, first, "/A (2020)/A (2020).mkv"),
            (second, second, "/A (2020)/A (2020) (1).mkv"),
        ],
        top_item_ids=[first.id, second.id],
        leaf_item_ids=[first.id, second.id],
    )
    ledger = TargetLedger(default_context=default_context)

    operations, _foreign, warnings = plan_metadata_operations(
        inputs, named, ledger, default_context
    )

    movie_nfos = [
        op for op in operations if op.target_path == "/A (2020)/movie.nfo"
    ]
    assert len(movie_nfos) == 2
    statuses = {op.status for op in movie_nfos}
    assert statuses == {"pending", "failed"}
    failed = next(op for op in movie_nfos if op.status == "failed")
    assert failed.error is not None and "目标路径冲突" in failed.error
    assert "/A (2020)/movie.nfo" in failed.error
    assert warnings
    pending = next(op for op in movie_nfos if op.status == "pending")
    assert pending.kind == "write_text"
    assert pending.payload["target"] == {
        "endpoint_id": endpoint.id,
        "root_path": "/Movies",
    }
    content = pending.payload["content"]
    expected_digest = canonical_text_digest(content)
    assert pending.payload["content_sha256"] == expected_digest
    assert pending.content_sha256 == expected_digest
    ledger_nfos = [
        op for op in ledger.operations() if op.target_path == "/A (2020)/movie.nfo"
    ]
    assert ledger_nfos == [pending]


def test_plan_directory_operations_creates_ancestor_chain_in_depth_order() -> None:
    default_context = TargetContext("ep", "/TV")
    snapshot = FakeSnapshot(
        {
            "/A": True,
            "/A/B": False,
            "/A/B/C": False,
            "/Z": True,
            "/U": None,
        }
    )
    owner_key = TargetKey.build(default_context, "/A/B")
    deep_owner_key = TargetKey.build(default_context, "/A/B/C")
    ops = [
        OperationDraft(
            kind="move",
            item_id="item-deep",
            role="video",
            source_path="/src/f.mkv",
            target_path="/A/B/C/f.mkv",
            payload={
                "target": {"endpoint_id": "ep", "root_path": "/TV"},
                "source": {"endpoint_id": "ep", "root_path": "/TV"},
            },
        ),
        OperationDraft(
            kind="write_text",
            item_id="item-z",
            role="nfo",
            source_path=None,
            target_path="/Z/z.nfo",
            payload={
                "target": {"endpoint_id": "ep", "root_path": "/TV"},
                "content": "x",
            },
        ),
        OperationDraft(
            kind="write_text",
            item_id="item-root",
            role="nfo",
            source_path=None,
            target_path="/root.nfo",
            payload={
                "target": {"endpoint_id": "ep", "root_path": "/TV"},
                "content": "x",
            },
        ),
        OperationDraft(
            kind="write_text",
            item_id="item-failed",
            role="nfo",
            source_path=None,
            target_path="/F/failed.nfo",
            payload={
                "target": {"endpoint_id": "ep", "root_path": "/TV"},
                "content": "x",
            },
            status="failed",
            error="failed",
        ),
        OperationDraft(
            kind="write_text",
            item_id="item-unavailable",
            role="nfo",
            source_path=None,
            target_path="/U/u.nfo",
            payload={
                "target": {"endpoint_id": "ep", "root_path": "/TV"},
                "content": "x",
            },
        ),
    ]

    mkdirs, skipped = plan_directory_operations(
        ops,
        snapshot,  # type: ignore[arg-type]
        default_context,
        {deep_owner_key: "item-deep", owner_key: "item-deep"},
    )

    paths = [op.target_path for op in mkdirs]
    assert paths.index("/A/B") < paths.index("/A/B/C")
    assert "/A/B" in paths and "/A/B/C" in paths
    assert "/" not in paths
    assert "/F" not in paths
    assert "/Z" not in paths
    assert "/U" in paths
    assert skipped == 2  # /A and /Z exist; /root has no parent directory
    deep = next(op for op in mkdirs if op.target_path == "/A/B/C")
    assert deep.item_id == "item-deep"
    assert deep.payload["target"] == {"endpoint_id": "ep", "root_path": "/TV"}
    unavailable = next(op for op in mkdirs if op.target_path == "/U")
    assert unavailable.status == "failed"
    assert unavailable.error == "目录不可用"


async def test_planner_async_plan_returns_snapshot_and_resolver(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(
        database, root_path="/Movies", media_type="movie"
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
    adapter = CountingAdapter(
        directories={"/Movies/A": [_file_entry("/Movies/A/old.mkv")]}
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        draft, snapshot, resolver = await planner.async_plan(None)
        try:
            assert isinstance(draft, PlanDraft)
            assert isinstance(snapshot, DirectorySnapshot)
            assert snapshot.exists(
                TargetContext(endpoint.id, library.root_path),
                "/A (2020)/A (2020).mkv",
            ) is False
            assert adapter.list_calls.count(("/Movies/A (2020)", 1)) == 1
        finally:
            await resolver.close()


async def test_planner_marks_directory_error_unavailable(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(
        database, root_path="/Movies", media_type="movie"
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
    adapter = CountingAdapter(
        directories={"/Movies/A": []},
        errors={"/Movies/A (2020)": AppError("connection refused")},
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        draft = await planner.plan(None)

    file_ops = [op for op in draft.operations if op.kind == "move"]
    assert len(file_ops) == 1
    assert file_ops[0].status == "failed"
    assert file_ops[0].error is not None and "目录不可用" in file_ops[0].error


async def test_planner_plan_constructs_resolver_and_closes_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.pipeline.planning import endpoints as endpoints_module
    from app.pipeline.planning import planner as planner_module

    library_id, endpoint_id = await seed_library(
        database, root_path="/Movies", media_type="movie"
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
    adapter = CountingAdapter(directories={"/Movies/A": []})
    closed: list[bool] = []
    original_close = endpoints_module.EndpointResolver.close

    async def tracking_close(self: endpoints_module.EndpointResolver) -> None:
        closed.append(True)
        await original_close(self)

    monkeypatch.setattr(
        endpoints_module.EndpointResolver, "close", tracking_close
    )
    assert planner_module.Planner is Planner
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        await planner.plan(None)

    assert closed


def test_metadata_and_strm_cascade_naming_unavailable_leaf() -> None:
    endpoint, library, item, _media_file, inputs = _movie_models()
    library.strm_options_json = {
        "metadata_target": "source",
        "strm_targets": [{"endpoint_id": endpoint.id, "root_path": "/Movies"}],
        "url_strategy": "direct",
    }
    item.metadata_json = {
        "title": "A",
        "year": 2020,
        "poster_url": "https://img/poster.jpg",
    }
    default_context = TargetContext(endpoint.id, library.root_path)
    failed_video = OperationDraft(
        kind="move",
        item_id=item.id,
        role="video",
        source_path="/A/old.mkv",
        target_path="/A (2020)/A (2020).mkv",
        payload={
            "target": {"endpoint_id": endpoint.id, "root_path": "/Movies"},
            "source": {"endpoint_id": endpoint.id, "root_path": "/Movies"},
        },
        status="failed",
        error="目录不可用",
    )
    named = NamedPlan(
        operations=[failed_video],
        leaf_records=[(item, item, "/A (2020)/A (2020).mkv")],
        top_item_ids=[item.id],
        leaf_item_ids=[item.id],
        target_dirs={item.id: "/A (2020)"},
        warnings=[],
        skipped_noop=0,
    )
    ledger = TargetLedger(default_context=default_context)

    operations, _foreign, _warnings = plan_metadata_operations(
        inputs, named, ledger, default_context
    )

    assert operations
    assert any(op.role == "movie_nfo" for op in operations)
    assert any(op.role == "strm" for op in operations)
    assert all(op.status == "failed" for op in operations)
    assert all(
        op.error is not None and "目录不可用" in op.error for op in operations
    )
    assert ledger.operations() == []


async def test_planner_fails_metadata_and_strm_for_unavailable_target_dirs(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(
        database, root_path="/Movies", media_type="movie"
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {
            "metadata_target": "both",
            "mirror": {
                "endpoint_id": endpoint_id,
                "root_path": "/Mirror/Movies",
            },
            "strm_targets": [
                {"endpoint_id": endpoint_id, "root_path": "/STRM/Movies"}
            ],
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
            "overview": "plot",
            "poster_url": "https://img/poster.jpg",
        },
    )
    await add_file(database, item_id, "/A/old.mkv")

    adapter = CountingAdapter(
        directories={"/Movies/A": [_file_entry("/Movies/A/old.mkv")]},
        errors={
            "/Mirror/Movies/A (2020)": AppError("connection refused"),
            "/STRM/Movies/A (2020)": AppError("connection refused"),
        },
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        draft = await planner.plan(None)

    mirror_ops = [
        op
        for op in draft.operations
        if op.payload.get("target", {}).get("root_path") == "/Mirror/Movies"
    ]
    strm_target_ops = [
        op
        for op in draft.operations
        if op.payload.get("target", {}).get("root_path") == "/STRM/Movies"
    ]
    assert mirror_ops
    assert strm_target_ops
    for operation in [*mirror_ops, *strm_target_ops]:
        assert operation.status == "failed"
        assert operation.error is not None and "目录不可用" in operation.error
    movie_nfo = [
        op
        for op in draft.operations
        if op.role == "movie_nfo"
        and op.payload.get("target", {}).get("root_path") == "/Movies"
    ]
    assert len(movie_nfo) == 1
    assert movie_nfo[0].status == "pending"
    assert movie_nfo[0].error is None


async def test_planner_does_not_leave_pending_metadata_for_naming_failed_leaf(
    database: Database,
) -> None:
    library_id, endpoint_id = await seed_library(
        database, root_path="/Movies", media_type="movie"
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.strm_options_json = {
            "metadata_target": "source",
            "strm_targets": [
                {"endpoint_id": endpoint_id, "root_path": "/STRM/Movies"}
            ],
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

    adapter = CountingAdapter(
        directories={
            "/Movies/A": [_file_entry("/Movies/A/old.mkv")],
            "/STRM/Movies/A (2020)": [],
        },
        errors={"/Movies/A (2020)": AppError("connection refused")},
    )
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        planner = Planner(
            db, library, endpoint, adapter, DEFAULT_TEMPLATES[MediaType.MOVIE]
        )
        draft = await planner.plan(None)

    metadata_ops = [
        op
        for op in draft.operations
        if op.role in {"movie_nfo", "poster", "strm"}
    ]
    assert metadata_ops
    assert all(op.status == "failed" for op in metadata_ops)
    assert all(
        op.error is not None and "目录不可用" in op.error for op in metadata_ops
    )
    assert not [
        op for op in draft.operations if op.status == "pending"
    ]
