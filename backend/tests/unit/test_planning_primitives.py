from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.adapters.base import DirPage, EndpointCapabilities
from app.core.errors import AppError, ValidationError
from app.db.models import Endpoint
from app.db.session import Database
from app.domain.target import TargetContext, TargetKey
from app.domain.values import FileInfo
from app.pipeline.planning import (
    DirectorySnapshot,
    EndpointResolver,
    TargetConflictError,
    TargetLedger,
)
from app.pipeline.planning.models import OperationDraft, PlanDraft


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'planning.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def _capabilities() -> EndpointCapabilities:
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


class CountingAdapter:
    def __init__(
        self,
        *,
        directories: dict[str, list[FileInfo]] | None = None,
        missing: set[str] | None = None,
        errors: dict[str, Exception] | None = None,
        max_page: int | None = None,
        delay: float = 0.0,
    ) -> None:
        self.endpoint_id = "ep-default"
        self.directories = directories or {}
        self.missing = missing or set()
        self.errors = errors or {}
        self.max_page = max_page
        self.delay = delay
        self.list_calls: list[tuple[str, int]] = []
        self.stat_calls: list[str] = []
        self.capabilities_calls = 0
        self.close_calls = 0
        self.active = 0
        self.max_active = 0

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        del refresh
        self.capabilities_calls += 1
        await asyncio.sleep(0)
        return _capabilities()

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
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            else:
                await asyncio.sleep(0)
            if path in self.missing:
                raise FileNotFoundError(path)
            error = self.errors.get(path)
            if error is not None:
                raise error
            entries = self.directories.get(path, [])
            size = min(page_size, self.max_page) if self.max_page else page_size
            start = (page - 1) * size
            return DirPage(
                path=path,
                entries=tuple(entries[start : start + size]),
                page=page,
                page_size=size,
                total=len(entries),
            )
        finally:
            self.active -= 1

    async def stat(self, path: str) -> FileInfo | None:
        self.stat_calls.append(path)
        return None

    async def aclose(self) -> None:
        self.close_calls += 1


def _entry(path: str, *, size: int = 1, is_dir: bool = False) -> FileInfo:
    return FileInfo(path=path, size=size, mtime_ms=123, is_dir=is_dir)


# ---------------------------------------------------------------------------
# OperationDraft / PlanDraft
# ---------------------------------------------------------------------------


def test_operation_draft_keeps_fields_and_adds_content_sha256() -> None:
    operation = OperationDraft(
        kind="write_text",
        item_id="item-1",
        role="episode_nfo",
        source_path=None,
        target_path="/A/a.nfo",
        payload={"target": {"endpoint_id": "ep", "root_path": "/TV"}, "content": "<a/>"},
    )
    assert operation.content_sha256 is None
    assert operation.confidence is None
    assert operation.status == "pending"
    with_sha = OperationDraft(
        kind="write_text",
        item_id="item-1",
        role="episode_nfo",
        source_path=None,
        target_path="/A/a.nfo",
        payload={},
        content_sha256="abc",
    )
    assert with_sha.content_sha256 == "abc"
    draft = PlanDraft()
    assert draft.operations == []
    assert draft.skipped_noop == 0
    assert draft.warnings == []


# ---------------------------------------------------------------------------
# EndpointResolver
# ---------------------------------------------------------------------------


async def test_resolver_default_endpoint_uses_default_adapter_and_caches(
    database: Database,
) -> None:
    default_endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/drive"
    )
    adapter = CountingAdapter()
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, default_endpoint, adapter)
        context = TargetContext("ep-default", "/TV")

        first = await resolver.resolve(context)
        second = await resolver.resolve(TargetContext("ep-default", "/TV"))

        assert first == second
        assert first[0] is adapter
        assert first[1] is default_endpoint
        assert first[2].driver == "fake"
        assert adapter.capabilities_calls == 1
        assert resolver.adapter_path(context, "/Show/a.mkv") == "/drive/TV/Show/a.mkv"
        assert resolver.context_for(default_endpoint, "TV/") == context

        await resolver.close()
        assert adapter.close_calls == 0


async def test_resolver_loads_non_default_endpoint_once_and_closes_it(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    import app.pipeline.planning.endpoints as endpoints_module

    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="mirror",
            kind="local",
            base_url="/mirror",
            root_path="/out",
            enabled=True,
        )
        db.add(endpoint)
        await db.commit()

        adapter = CountingAdapter()
        adapter.endpoint_id = endpoint.id
        built: list[str] = []

        def fake_build(ep: Endpoint) -> CountingAdapter:
            built.append(ep.id)
            return adapter

        monkeypatch.setattr(endpoints_module, "build_adapter", fake_build)
        default_endpoint = Endpoint(
            id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
        )
        default_adapter = CountingAdapter()
        resolver = EndpointResolver(db, default_endpoint, default_adapter)
        context = TargetContext(endpoint.id, "/TV")

        results = await asyncio.gather(
            resolver.resolve(context),
            resolver.resolve(context),
            resolver.resolve(context),
        )

        assert all(result[0] is adapter for result in results)
        assert all(result[1] is endpoint for result in results)
        assert all(result[2].driver == "fake" for result in results)
        assert built == [endpoint.id]
        assert adapter.capabilities_calls == 1
        assert resolver.adapter_path(context, "/a.mkv") == "/out/TV/a.mkv"

        await resolver.close()
        await resolver.close()
        assert adapter.close_calls == 1
        assert default_adapter.close_calls == 0


async def test_resolver_rejects_missing_disabled_and_unresolved_endpoints(
    database: Database,
) -> None:
    async with database.session_factory() as db:
        disabled = Endpoint(
            name="disabled",
            kind="local",
            base_url="/mirror",
            root_path="/out",
            enabled=False,
        )
        db.add(disabled)
        await db.commit()

        default_endpoint = Endpoint(
            id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
        )
        resolver = EndpointResolver(db, default_endpoint, CountingAdapter())

        with pytest.raises(ValidationError):
            await resolver.resolve(TargetContext("ep-missing", "/"))
        with pytest.raises(ValidationError):
            await resolver.resolve(TargetContext(disabled.id, "/"))
        with pytest.raises(ValidationError):
            resolver.adapter_path(TargetContext(disabled.id, "/"), "/a")


# ---------------------------------------------------------------------------
# DirectorySnapshot
# ---------------------------------------------------------------------------


async def test_snapshot_lists_each_directory_once_and_queries_entries(
    database: Database,
) -> None:
    adapter = CountingAdapter(
        directories={
            "/TV/A": [
                _entry("/TV/A/new.mkv", size=10),
                _entry("/TV/A/Sub", is_dir=True),
            ]
        }
    )
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
    )
    context = TargetContext("ep-default", "/")
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(
            resolver, {context: {"/TV/A", "/TV/A/"}}
        )

    assert adapter.list_calls == [("/TV/A", 1)]
    assert adapter.stat_calls == []
    entries = snapshot.entries(context, "/TV/A")
    assert entries is not None
    assert [entry.path for entry in entries] == ["/TV/A/new.mkv", "/TV/A/Sub"]
    assert snapshot.entries(context, "/TV/A/") == entries
    assert snapshot.exists(context, "/TV/A/new.mkv") is True
    assert snapshot.exists(context, "/TV/A/Sub") is True
    assert snapshot.exists(context, "/TV/A/missing.mkv") is False
    info = snapshot.info(context, "/TV/A/new.mkv")
    assert info is not None and info.size == 10
    assert snapshot.info(context, "/TV/A/missing.mkv") is None
    # The directory path itself is not resolved from its own entries.
    assert snapshot.info(context, "/TV/A") is None
    # Preloaded directory existence is known even when its parent was not listed.
    assert snapshot.exists(context, "/TV/A") is True
    assert snapshot.exists(context, "/TV/A/Sub") is True


async def test_snapshot_rewrites_entries_relative_to_context_root(
    database: Database,
) -> None:
    adapter = CountingAdapter(
        directories={"/drive/TV/A": [_entry("/drive/TV/A/new.mkv", size=7)]}
    )
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/drive"
    )
    context = TargetContext("ep-default", "/TV")
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(resolver, {context: {"/A"}})

    assert adapter.list_calls == [("/drive/TV/A", 1)]
    info = snapshot.info(context, "/A/new.mkv")
    assert info is not None and info.path == "/A/new.mkv"
    assert snapshot.exists(context, "/A/new.mkv") is True
    assert snapshot.exists(context, "/A/") is True


async def test_snapshot_distinguishes_missing_from_unavailable(
    database: Database,
) -> None:
    adapter = CountingAdapter(
        missing={"/TV/Missing"},
        errors={
            "/TV/ZhMissing": AppError("目录不存在"),
            "/TV/Down": AppError("connection refused"),
            "/TV/OsError": OSError("disk failure"),
        },
    )
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
    )
    context = TargetContext("ep-default", "/")
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(
            resolver,
            {
                context: {
                    "/TV/Missing",
                    "/TV/ZhMissing",
                    "/TV/Down",
                    "/TV/OsError",
                }
            },
        )
        unknown_context = TargetContext("ep-unknown", "/")
        snapshot_with_unknown = await DirectorySnapshot.preload(
            resolver, {unknown_context: {"/X"}}
        )

    assert len(adapter.list_calls) == 4
    assert adapter.list_calls.count(("/TV/Missing", 1)) == 1
    assert snapshot.entries(context, "/TV/Missing") == ()
    assert snapshot.entries(context, "/TV/ZhMissing") == ()
    assert snapshot.exists(context, "/TV/Missing/a") is False
    assert snapshot.exists(context, "/TV/Missing") is False
    assert snapshot.exists(context, "/TV/ZhMissing/a") is False
    assert snapshot.info(context, "/TV/Missing/a") is None

    for unavailable in ("/TV/Down", "/TV/OsError"):
        assert snapshot.entries(context, unavailable) is None
        assert snapshot.exists(context, f"{unavailable}/a") is None
        assert snapshot.exists(context, unavailable) is None
        assert snapshot.info(context, f"{unavailable}/a") is None

    assert snapshot.entries(unknown_context, "/X") is None
    assert snapshot_with_unknown.exists(unknown_context, "/X/a") is None
    assert snapshot_with_unknown.exists(unknown_context, "/X") is None


async def test_snapshot_exists_root_distinguishes_missing_and_unavailable(
    database: Database,
) -> None:
    missing_adapter = CountingAdapter(missing={"/"})
    unavailable_adapter = CountingAdapter(errors={"/": AppError("connection failed")})
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
    )
    context = TargetContext("ep-default", "/")
    async with database.session_factory() as db:
        missing_snapshot = await DirectorySnapshot.preload(
            EndpointResolver(db, endpoint, missing_adapter), {context: {"/"}}
        )
        unavailable_snapshot = await DirectorySnapshot.preload(
            EndpointResolver(db, endpoint, unavailable_adapter), {context: {"/"}}
        )

    assert missing_snapshot.entries(context, "/") == ()
    assert missing_snapshot.exists(context, "/") is False
    assert unavailable_snapshot.entries(context, "/") is None
    assert unavailable_snapshot.exists(context, "/") is None


async def test_snapshot_paginates_until_total(database: Database) -> None:
    entries = [_entry(f"/TV/A/f{index}.mkv") for index in range(5)]
    adapter = CountingAdapter(directories={"/TV/A": entries}, max_page=2)
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
    )
    context = TargetContext("ep-default", "/")
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(resolver, {context: {"/TV/A"}})

    assert adapter.list_calls == [("/TV/A", 1), ("/TV/A", 2), ("/TV/A", 3)]
    listed = snapshot.entries(context, "/TV/A")
    assert listed is not None
    assert [entry.path for entry in listed] == [
        f"/TV/A/f{index}.mkv" for index in range(5)
    ]


async def test_snapshot_respects_concurrency_bound(database: Database) -> None:
    adapter = CountingAdapter(delay=0.01)
    endpoint = Endpoint(
        id="ep-default", name="lib", kind="local", base_url="/media", root_path="/"
    )
    context = TargetContext("ep-default", "/")
    directories = {f"/TV/D{index}" for index in range(6)}
    async with database.session_factory() as db:
        resolver = EndpointResolver(db, endpoint, adapter)
        snapshot = await DirectorySnapshot.preload(
            resolver, {context: directories}, concurrency=2
        )

    assert len(adapter.list_calls) == 6
    assert adapter.max_active <= 2
    for index in range(6):
        assert snapshot.entries(context, f"/TV/D{index}") == ()


# ---------------------------------------------------------------------------
# TargetLedger
# ---------------------------------------------------------------------------


def _target_context(key: TargetKey) -> dict[str, str]:
    return {"endpoint_id": key.endpoint_id, "root_path": key.target_root}


def write_op(
    key: TargetKey,
    *,
    content: str,
    item_id: str = "item-a",
    role: str = "episode_nfo",
) -> OperationDraft:
    return OperationDraft(
        kind="write_text",
        item_id=item_id,
        role=role,
        source_path=None,
        target_path=key.path,
        payload={"target": _target_context(key), "content": content},
    )


def upload_op(
    key: TargetKey,
    *,
    source_url: str,
    item_id: str = "item-a",
    role: str = "poster",
) -> OperationDraft:
    return OperationDraft(
        kind="upload",
        item_id=item_id,
        role=role,
        source_path=None,
        target_path=key.path,
        payload={"target": _target_context(key), "source_url": source_url},
    )


def rename_op(
    key: TargetKey,
    *,
    source_path: str,
    item_id: str = "item-a",
    kind: str = "rename",
) -> OperationDraft:
    return OperationDraft(
        kind=kind,
        item_id=item_id,
        role="video",
        source_path=source_path,
        target_path=key.path,
        payload={"target": _target_context(key), "source": _target_context(key)},
    )


def test_ledger_merges_same_content_and_rejects_different() -> None:
    key = TargetKey("ep1", "/TV", "/A/a.nfo")
    ledger = TargetLedger()
    first = write_op(key, content="<a/>", item_id="item-a")
    ledger.add(first)
    ledger.add(write_op(key, content="<a/>", item_id="item-b"))
    assert ledger.operations() == [first]
    assert ledger.skipped_noop == 1

    with pytest.raises(TargetConflictError) as exc_info:
        ledger.add(write_op(key, content="<b/>", item_id="item-c"))
    assert exc_info.value.key == key
    assert exc_info.value.existing_item_id == "item-a"
    assert ledger.operations() == [first]
    assert ledger.skipped_noop == 1
    assert ledger.warnings()

    with pytest.raises(TargetConflictError) as reserve_info:
        ledger.reserve(key)
    assert reserve_info.value.key == key
    assert reserve_info.value.existing_item_id == "item-a"


def test_ledger_uses_canonical_digest_for_write_text() -> None:
    key = TargetKey("ep1", "/TV", "/A/a.nfo")
    ledger = TargetLedger()
    first = write_op(
        key, content="<movie><dateadded>2026-01-01</dateadded><title>X</title></movie>"
    )
    ledger.add(first)
    ledger.add(
        write_op(
            key,
            content="<movie><dateadded>2026-02-02</dateadded><title>X</title></movie>",
            item_id="item-b",
        )
    )
    assert ledger.operations() == [first]
    assert ledger.skipped_noop == 1


def test_ledger_merges_upload_by_source_url_and_conflicts_otherwise() -> None:
    key = TargetKey("ep1", "/TV", "/A/poster.jpg")
    ledger = TargetLedger()
    first = upload_op(key, source_url="https://example.test/p.jpg", item_id="item-a")
    ledger.add(first)
    ledger.add(
        upload_op(key, source_url="https://example.test/p.jpg", item_id="item-b")
    )
    assert ledger.operations() == [first]
    assert ledger.skipped_noop == 1

    with pytest.raises(TargetConflictError) as exc_info:
        ledger.add(
            upload_op(key, source_url="https://example.test/other.jpg", item_id="item-c")
        )
    assert exc_info.value.existing_item_id == "item-a"

    with pytest.raises(TargetConflictError):
        ledger.add(write_op(key, content="<a/>", item_id="item-c"))


def test_ledger_conflicts_between_write_and_upload_on_same_key() -> None:
    key = TargetKey("ep1", "/TV", "/A/thing")
    ledger = TargetLedger()
    ledger.add(write_op(key, content="data", item_id="item-write"))
    with pytest.raises(TargetConflictError) as exc_info:
        ledger.add(upload_op(key, source_url="https://example.test/a", item_id="item-up"))
    assert exc_info.value.existing_item_id == "item-write"


def test_ledger_reserve_and_rename_move_occupancy() -> None:
    key = TargetKey("ep1", "/TV", "/A/target.mkv")
    ledger = TargetLedger()
    ledger.reserve(key)
    with pytest.raises(TargetConflictError) as reserve_info:
        ledger.reserve(key)
    assert reserve_info.value.existing_item_id is None
    with pytest.raises(TargetConflictError):
        ledger.add(write_op(key, content="<a/>"))
    assert ledger.operations() == []

    other_key = TargetKey("ep1", "/TV", "/A/other.mkv")
    rename = rename_op(other_key, source_path="/A/source.mkv", item_id="item-move")
    ledger.add(rename)
    assert ledger.operations() == [rename]
    with pytest.raises(TargetConflictError) as exc_info:
        ledger.add(write_op(other_key, content="<a/>", item_id="item-w"))
    assert exc_info.value.existing_item_id == "item-move"
    with pytest.raises(TargetConflictError):
        ledger.reserve(other_key)


def test_ledger_rename_claims_reserved_target_placeholder() -> None:
    key = TargetKey("ep1", "/TV", "/A/target.mkv")
    source_key = TargetKey("ep1", "/TV", "/A/source.mkv")
    ledger = TargetLedger()
    ledger.reserve(key)
    ledger.reserve(source_key)
    operation = rename_op(key, source_path="/A/source.mkv", item_id="item-move")
    ledger.add(operation)
    assert ledger.operations() == [operation]
    assert ledger.skipped_noop == 0
    with pytest.raises(TargetConflictError):
        ledger.add(write_op(source_key, content="<a/>"))
    with pytest.raises(TargetConflictError):
        ledger.add(rename_op(key, source_path="/A/other.mkv", item_id="item-2"))


def test_ledger_conflicts_when_content_discriminator_missing() -> None:
    write_key = TargetKey("ep1", "/TV", "/A/write.nfo")
    write_ledger = TargetLedger()
    write_ledger.add(
        OperationDraft(
            kind="write_text",
            item_id="item-a",
            role="episode_nfo",
            source_path=None,
            target_path=write_key.path,
            payload={"target": _target_context(write_key)},
        )
    )
    with pytest.raises(TargetConflictError) as write_info:
        write_ledger.add(
            OperationDraft(
                kind="write_text",
                item_id="item-b",
                role="episode_nfo",
                source_path=None,
                target_path=write_key.path,
                payload={"target": _target_context(write_key)},
            )
        )
    assert write_info.value.existing_item_id == "item-a"
    assert len(write_ledger.operations()) == 1
    assert write_ledger.skipped_noop == 0

    upload_key = TargetKey("ep1", "/TV", "/A/poster.jpg")
    upload_ledger = TargetLedger()
    upload_ledger.add(
        OperationDraft(
            kind="upload",
            item_id="item-a",
            role="poster",
            source_path=None,
            target_path=upload_key.path,
            payload={"target": _target_context(upload_key)},
        )
    )
    with pytest.raises(TargetConflictError) as upload_info:
        upload_ledger.add(
            OperationDraft(
                kind="upload",
                item_id="item-b",
                role="poster",
                source_path=None,
                target_path=upload_key.path,
                payload={"target": _target_context(upload_key)},
            )
        )
    assert upload_info.value.existing_item_id == "item-a"
    assert len(upload_ledger.operations()) == 1
    assert upload_ledger.skipped_noop == 0


def test_ledger_supports_payload_json_operations() -> None:
    key = TargetKey("ep1", "/TV", "/A/a.nfo")
    ledger = TargetLedger()
    legacy_a = SimpleNamespace(
        kind="write_text",
        item_id="item-a",
        target_path=key.path,
        payload_json={"target": _target_context(key), "content": "<a/>"},
    )
    legacy_b = SimpleNamespace(
        kind="write_text",
        item_id="item-b",
        target_path=key.path,
        payload_json={"target": _target_context(key), "content": "<a/>"},
    )
    ledger.add(legacy_a)  # type: ignore[arg-type]
    ledger.add(legacy_b)  # type: ignore[arg-type]
    assert ledger.operations() == [legacy_a]
    assert ledger.skipped_noop == 1


def test_ledger_uses_default_context_when_target_missing() -> None:
    context = TargetContext("ep1", "/TV")
    key = TargetKey("ep1", "/TV", "/A/a.nfo")
    ledger = TargetLedger(context)
    operation = OperationDraft(
        kind="write_text",
        item_id="item-a",
        role=None,
        source_path=None,
        target_path=key.path,
        payload={"content": "<a/>"},
    )
    ledger.add(operation)
    assert ledger.operations() == [operation]


def test_ledger_dedupes_mkdir_operations() -> None:
    key = TargetKey("ep1", "/TV", "/A")
    ledger = TargetLedger()
    first = OperationDraft(
        kind="mkdir",
        item_id="item-a",
        role=None,
        source_path=None,
        target_path=key.path,
        payload={"target": _target_context(key)},
    )
    second = OperationDraft(
        kind="mkdir",
        item_id="item-b",
        role=None,
        source_path=None,
        target_path=key.path,
        payload={"target": _target_context(key)},
    )
    ledger.add(first)
    ledger.add(second)
    assert ledger.operations() == [first]
    assert ledger.skipped_noop == 1
    with pytest.raises(TargetConflictError):
        ledger.add(write_op(key, content="<a/>"))
