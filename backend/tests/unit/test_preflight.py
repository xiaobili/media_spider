"""Unit tests for batch preflight rules, artifacts and dependency cascades."""

from __future__ import annotations

from pathlib import Path

import pytest
from app.adapters.base import DirPage, EndpointCapabilities
from app.core.errors import AppError
from app.db.models import Endpoint, Library
from app.db.session import Database
from app.domain.digests import canonical_text_digest
from app.domain.target import TargetContext, TargetKey
from app.domain.values import FileInfo
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.preflight import BACKUP_LIMIT_BYTES, PreflightService
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services.artifact_service import record_artifact


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'preflight.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def _capabilities(**overrides: bool) -> EndpointCapabilities:
    values = {
        "list": True,
        "stat": True,
        "mkdir": True,
        "rename": True,
        "move": True,
        "upload": True,
        "write_text": True,
        "delete": True,
        "hash": True,
        "playback_url": False,
        "driver": "fake",
    }
    values.update(overrides)
    return EndpointCapabilities(**values)


class FakeEndpoint:
    def __init__(
        self,
        endpoint_id: str = "ep",
        *,
        directories: dict[str, list[FileInfo]] | None = None,
        errors: dict[str, Exception] | None = None,
        stat_results: dict[str, FileInfo] | None = None,
        capabilities: EndpointCapabilities | None = None,
    ) -> None:
        self.endpoint_id = endpoint_id
        self.directories = directories or {}
        self.errors = errors or {}
        self.stat_results = stat_results or {}
        self._caps = capabilities or _capabilities()
        self.capabilities_calls = 0
        self.stat_calls: list[str] = []

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        del refresh
        self.capabilities_calls += 1
        return self._caps

    async def list_dir(
        self,
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> DirPage:
        del refresh
        error = self.errors.get(path)
        if error is not None:
            raise error
        if path not in self.directories:
            raise FileNotFoundError(path)
        entries = tuple(self.directories[path])
        start = (page - 1) * page_size
        return DirPage(
            path=path,
            entries=entries[start : start + page_size],
            page=page,
            page_size=page_size,
            total=len(entries),
        )

    async def stat(self, path: str) -> FileInfo | None:
        self.stat_calls.append(path)
        return self.stat_results.get(path)


async def seed(
    database: Database, *, root_path: str = "/Movies"
) -> tuple[Endpoint, Library]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            id="ep", name="local", kind="local", base_url="/media", root_path="/"
        )
        db.add(endpoint)
        library = Library(
            id="lib",
            name="Movies",
            endpoint_id=endpoint.id,
            root_path=root_path,
            media_type="movie",
        )
        db.add(library)
        await db.commit()
        return endpoint, library


def context_dict(context: TargetContext) -> dict[str, str]:
    return {"endpoint_id": context.endpoint_id, "root_path": context.root_path}


async def run_preflight(
    database: Database,
    endpoint: Endpoint,
    library: Library,
    adapter: FakeEndpoint,
    operations: list[OperationDraft],
    directories: dict[TargetContext, set[str]],
) -> list[OperationDraft]:
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        try:
            snapshot = await DirectorySnapshot.preload(resolver, directories)
            service = PreflightService(db, library, endpoint, resolver, snapshot)
            return await service.preflight(operations)
        finally:
            await resolver.close()


async def record(database: Database, key: TargetKey, **kwargs: object) -> None:
    async with database.session_factory() as db:
        await record_artifact(
            db,
            key=key,
            content_sha256=str(kwargs.get("content_sha256", "")),
            source_url=kwargs.get("source_url"),  # type: ignore[arg-type]
            size=kwargs.get("size"),  # type: ignore[arg-type]
            mtime_ms=kwargs.get("mtime_ms"),  # type: ignore[arg-type]
            op_id=str(kwargs.get("op_id", "op_prev")),
            changeset_id=str(kwargs.get("changeset_id", "cs_prev")),
        )
        await db.commit()


def write_op(
    key: TargetKey,
    *,
    content: str,
    role: str = "movie_nfo",
    payload_extra: dict[str, object] | None = None,
    content_sha256: str | None = None,
) -> OperationDraft:
    payload: dict[str, object] = {
        "target": context_dict(
            TargetContext(key.endpoint_id, key.target_root)
        ),
        "content": content,
        "content_sha256": content_sha256 or canonical_text_digest(content),
    }
    if payload_extra:
        payload.update(payload_extra)
    return OperationDraft(
        kind="write_text",
        item_id="item-1",
        role=role,
        source_path=None,
        target_path=key.path,
        payload=payload,
        content_sha256=content_sha256,
    )


def upload_op(
    key: TargetKey, *, source_url: str = "https://img.example/poster.jpg"
) -> OperationDraft:
    return OperationDraft(
        kind="upload",
        item_id="item-1",
        role="poster",
        source_path=None,
        target_path=key.path,
        payload={
            "target": context_dict(TargetContext(key.endpoint_id, key.target_root)),
            "source_url": source_url,
        },
    )


async def test_write_text_skips_when_artifact_matches_and_mtime_missing(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    key = TargetKey.build(context, "/A/movie.nfo")
    content = "<movie />"
    digest = canonical_text_digest(content)
    encoded = content.encode()
    await record(
        database,
        key,
        content_sha256=digest,
        size=len(encoded),
        mtime_ms=None,
    )
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(
                    path="/Movies/A/movie.nfo",
                    size=len(encoded),
                    mtime_ms=None,
                )
            ]
        }
    )
    operation = write_op(key, content=content)

    [result] = await run_preflight(
        database, endpoint, library, adapter, [operation], {context: {"/A"}}
    )

    assert result.status == "skipped"
    assert result.error is None
    assert result.content_sha256 == digest


async def test_write_text_rewrites_when_artifact_stat_differs(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    size_key = TargetKey.build(context, "/A/movie.nfo")
    mtime_key = TargetKey.build(context, "/B/movie.nfo")
    content = "<movie />"
    digest = canonical_text_digest(content)
    encoded = content.encode()
    await record(
        database,
        size_key,
        content_sha256=digest,
        size=len(encoded),
        mtime_ms=123,
    )
    await record(
        database,
        mtime_key,
        content_sha256=digest,
        size=len(encoded),
        mtime_ms=123,
    )
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(
                    path="/Movies/A/movie.nfo",
                    size=len(encoded) + 1,
                    mtime_ms=123,
                )
            ],
            "/Movies/B": [
                FileInfo(
                    path="/Movies/B/movie.nfo",
                    size=len(encoded),
                    mtime_ms=456,
                )
            ],
        }
    )
    operations = [
        write_op(size_key, content=content),
        write_op(mtime_key, content=content),
    ]

    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        operations,
        {context: {"/A", "/B"}},
    )

    assert [result.status for result in results] == ["pending", "pending"]


async def test_write_text_skips_when_both_mtimes_match(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    key = TargetKey.build(context, "/A/movie.nfo")
    content = "<movie />"
    encoded = content.encode()
    await record(
        database,
        key,
        content_sha256=canonical_text_digest(content),
        size=len(encoded),
        mtime_ms=123,
    )
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(
                    path="/Movies/A/movie.nfo",
                    size=len(encoded),
                    mtime_ms=123,
                )
            ]
        }
    )

    [result] = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [write_op(key, content=content)],
        {context: {"/A"}},
    )

    assert result.status == "skipped"


async def test_upload_not_skipped_by_size_only(database: Database) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    key = TargetKey.build(context, "/A/poster.jpg")
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(path="/Movies/A/poster.jpg", size=100, mtime_ms=123)
            ]
        }
    )

    [result] = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [upload_op(key)],
        {context: {"/A"}},
    )

    assert result.status == "pending"
    assert result.error is None


async def test_upload_skips_only_when_artifact_source_matches(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    key = TargetKey.build(context, "/A/poster.jpg")
    await record(
        database,
        key,
        content_sha256="digest",
        source_url="https://img.example/poster.jpg",
        size=100,
        mtime_ms=123,
    )
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(path="/Movies/A/poster.jpg", size=100, mtime_ms=123)
            ]
        }
    )

    operations = [
        upload_op(key, source_url="https://img.example/poster.jpg"),
        upload_op(key, source_url="https://img.example/other.jpg"),
    ]
    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        operations,
        {context: {"/A"}},
    )

    assert [result.status for result in results] == ["skipped", "pending"]


async def test_mkdir_failure_cascades_to_descendant(database: Database) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    adapter = FakeEndpoint(capabilities=_capabilities(mkdir=False))
    target_context = context_dict(context)
    mkdir = OperationDraft(
        kind="mkdir",
        item_id="item-1",
        role=None,
        source_path=None,
        target_path="/A",
        payload={"target": target_context},
    )
    child_key = TargetKey.build(context, "/A/movie.nfo")
    write = write_op(child_key, content="<movie />")

    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [mkdir, write],
        {context: {"/A"}},
    )

    assert results[0].status == "failed"
    assert results[0].error == "端点不支持 mkdir"
    assert results[1].status == "failed"
    assert results[1].error is not None
    assert "依赖操作未就绪" in results[1].error


async def test_overwrite_target_over_backup_limit_fails(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    key = TargetKey.build(context, "/A/movie.nfo")
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(
                    path="/Movies/A/movie.nfo",
                    size=BACKUP_LIMIT_BYTES + 1,
                    mtime_ms=123,
                )
            ]
        }
    )

    [result] = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [write_op(key, content="<movie />")],
        {context: {"/A"}},
    )

    assert result.status == "failed"
    assert result.error is not None
    assert "备份上限" in result.error


async def test_skipped_mkdir_does_not_block_descendant(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    adapter = FakeEndpoint(directories={"/Movies/A": []})
    target_context = context_dict(context)
    mkdir = OperationDraft(
        kind="mkdir",
        item_id="item-1",
        role=None,
        source_path=None,
        target_path="/A",
        payload={"target": target_context},
    )
    key = TargetKey.build(context, "/A/movie.nfo")

    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [mkdir, write_op(key, content="<movie />")],
        {context: {"/A"}},
    )

    assert [result.status for result in results] == ["skipped", "pending"]


async def test_preserves_planning_failed_operation_and_cascades(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    adapter = FakeEndpoint()
    target_context = context_dict(context)
    failed_mkdir = OperationDraft(
        kind="mkdir",
        item_id="item-1",
        role=None,
        source_path=None,
        target_path="/A",
        payload={"target": target_context},
        status="failed",
        error="目录不可用",
    )
    key = TargetKey.build(context, "/A/movie.nfo")

    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [failed_mkdir, write_op(key, content="<movie />")],
        {context: {"/A"}},
    )

    assert results[0].status == "failed"
    assert results[0].error == "目录不可用"
    assert results[1].status == "failed"
    assert results[1].error is not None
    assert "依赖操作未就绪" in results[1].error


async def test_unavailable_nested_directory_fails_target(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(path="/Movies/A/B", size=0, mtime_ms=0, is_dir=True)
            ]
        },
        errors={"/Movies/A/B": AppError("connection refused")},
    )
    key = TargetKey.build(context, "/A/B/movie.nfo")

    [result] = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        [write_op(key, content="<movie />")],
        {context: {"/A", "/A/B"}},
    )

    assert result.status == "failed"
    assert result.error == "目录不可用"


async def test_strm_existing_skipped_and_direct_pending(
    database: Database,
) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    existing = TargetKey.build(context, "/A/existing.strm")
    missing = TargetKey.build(context, "/A/missing.strm")
    adapter = FakeEndpoint(
        directories={
            "/Movies/A": [
                FileInfo(path="/Movies/A/existing.strm", size=10, mtime_ms=123)
            ]
        }
    )
    operations = [
        write_op(
            existing,
            content="/api/stream/x",
            role="strm",
            payload_extra={"url_strategy": "direct"},
        ),
        write_op(
            missing,
            content="/api/stream/y",
            role="strm",
            payload_extra={"url_strategy": "direct"},
        ),
    ]

    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        operations,
        {context: {"/A"}},
    )

    assert results[0].status == "skipped"
    assert results[1].status == "pending"


async def test_rename_validates_source_and_target(database: Database) -> None:
    endpoint, library = await seed(database)
    context = TargetContext(endpoint.id, library.root_path)
    adapter = FakeEndpoint(
        directories={
            "/Movies/src": [
                FileInfo(path="/Movies/src/old.mkv", size=100, mtime_ms=123),
                FileInfo(path="/Movies/src/taken.mkv", size=10, mtime_ms=123),
            ],
            "/Movies/dst": [
                FileInfo(path="/Movies/dst/taken.mkv", size=10, mtime_ms=123)
            ],
        }
    )
    target_context = context_dict(context)
    source_context = context_dict(context)

    def move_op(
        source: str, target: str, *, source_size: int = 100
    ) -> OperationDraft:
        payload: dict[str, object] = {
            "source": source_context,
            "target": target_context,
        }
        return OperationDraft(
            kind="move",
            item_id=target,
            role="video",
            source_path=source,
            target_path=target,
            payload=payload,
            source_size=source_size,
            source_mtime_ms=123,
        )

    operations = [
        move_op("/src/old.mkv", "/dst/new.mkv"),
        move_op("/src/old.mkv", "/dst/taken.mkv"),
        move_op("/src/missing.mkv", "/dst/new2.mkv"),
        move_op("/src/old.mkv", "/dst/changed.mkv", source_size=200),
    ]
    results = await run_preflight(
        database,
        endpoint,
        library,
        adapter,
        operations,
        {context: {"/src", "/dst"}},
    )

    assert results[0].status == "pending"
    assert results[1].status == "failed"
    assert results[1].error == "目标路径已存在"
    assert results[2].status == "failed"
    assert results[2].error == "源文件不存在"
    assert results[3].status == "failed"
    assert results[3].error == "源文件大小已变化"
    assert adapter.stat_calls == []
