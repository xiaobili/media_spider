"""End-to-end acceptance tests for the changeset rewrite (plan, apply, undo)."""

from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from app.adapters.base import DirPage, EndpointCapabilities
from app.adapters.local import LocalEndpoint
from app.core.errors import AppError, ErrorCode
from app.db.models import (
    ChangeSet,
    Endpoint,
    Library,
    MediaFile,
    MediaItem,
    TargetArtifact,
)
from app.db.session import Database
from app.domain.digests import canonical_text_digest
from app.domain.values import FileInfo
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services import changeset_service
from app.services.backup_service import BackupStore

MTIME = 1_700_000_000_000


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'acceptance.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def _write(path: Path, content: bytes, mtime_ms: int = MTIME) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def _seed_movie_library(
    database: Database,
    media: Path,
    *,
    strm_options: dict | None = None,
) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local",
            kind="local",
            base_url=str(media),
            root_path="/",
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
            strm_options_json=strm_options or {},
        )
        db.add(library)
        await db.commit()
        return library.id, endpoint.id


async def _add_movie(
    database: Database,
    library_id: str,
    *,
    item_id: str,
    file_id: str,
    name: str,
    file_path: str,
    size: int = 5,
    year: int = 2026,
) -> None:
    async with database.session_factory() as db:
        db.add(
            MediaItem(
                id=item_id,
                library_id=library_id,
                kind="movie",
                source_path=f"/{name}",
                parsed_title=name,
                year=year,
                status="matched",
                metadata_json={"title": name, "year": year},
                confidence=90,
            )
        )
        await db.flush()
        db.add(
            MediaFile(
                id=file_id,
                item_id=item_id,
                path=file_path,
                role="video",
                size=size,
                mtime_ms=MTIME,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()


async def _executor_for(
    database: Database,
    library_id: str,
    adapter: object,
    backup_dir: Path,
) -> ChangesetExecutor:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint = await db.get(Endpoint, library.endpoint_id)
        assert endpoint is not None
    return ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,  # type: ignore[arg-type]
        BackupStore(database, backup_dir),
        WriteCoordinator(),
    )


class CountingPlanningEndpoint:
    """Fake endpoint that records remote calls made while planning."""

    def __init__(self, directories: dict[str, list[FileInfo]]) -> None:
        self.endpoint_id = "ep-planning"
        self.directories = directories
        self.list_calls: list[tuple[str, int]] = []
        self.stat_calls: list[str] = []
        self.read_calls: list[str] = []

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
        if path not in self.directories:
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

    async def read_bytes(self, path: str, limit: int) -> bytes:
        del limit
        self.read_calls.append(path)
        raise AssertionError("planning must not read target contents")

    async def aclose(self) -> None:
        return None


async def test_plan_listing_calls_scale_with_directories_not_items(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    groups = 20
    per_group = 25
    source_entries: list[FileInfo] = []

    async with database.session_factory() as db:
        endpoint = Endpoint(
            id="ep-planning",
            name="planning",
            kind="local",
            base_url="/media",
            root_path="/",
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            id="lib-planning",
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            write_concurrency=2,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.flush()
        items: list[MediaItem] = []
        files: list[MediaFile] = []
        for group in range(groups):
            title = f"Group {group:02d}"
            for index in range(per_group):
                item_id = f"item_{group:02d}_{index:02d}"
                file_path = f"/source/{group:02d}_{index:02d}.mkv"
                items.append(
                    MediaItem(
                        id=item_id,
                        library_id=library.id,
                        kind="movie",
                        source_path=file_path,
                        parsed_title=title,
                        year=2026,
                        status="matched",
                        metadata_json={"title": title, "year": 2026},
                        confidence=90,
                    )
                )
                files.append(
                    MediaFile(
                        id=f"file_{group:02d}_{index:02d}",
                        item_id=item_id,
                        path=file_path,
                        role="video",
                        size=5,
                        mtime_ms=MTIME,
                        last_seen_at="2026-01-01T00:00:00.000Z",
                    )
                )
                source_entries.append(
                    FileInfo(
                        path=f"/Movies/source/{group:02d}_{index:02d}.mkv",
                        size=5,
                        mtime_ms=MTIME,
                        is_dir=False,
                    )
                )
        db.add_all(items)
        await db.flush()
        db.add_all(files)
        await db.commit()

    adapter = CountingPlanningEndpoint({"/Movies/source": source_entries})
    monkeypatch.setattr(
        changeset_service, "build_adapter", lambda endpoint: adapter
    )
    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id="lib-planning"
        )
        operations = await changeset_service.get_operations(db, changeset.id)

    counts = Counter(adapter.list_calls)
    duplicates = [call for call, count in counts.items() if count > 1]
    expected_directories = groups + 1  # target directories + shared source dir
    assert duplicates == []
    assert len(adapter.list_calls) <= expected_directories
    assert adapter.stat_calls == []
    assert adapter.read_calls == []
    assert sum(1 for op in operations if op.kind == "move") == groups * per_group
    assert all(op.status != "failed" for op in operations)


class CountingLocalEndpoint(LocalEndpoint):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.write_text_calls: list[str] = []

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        self.write_text_calls.append(target)
        await super().write_text(target, content, overwrite=overwrite)


class NoMtimeCountingLocalEndpoint(CountingLocalEndpoint):
    """Local endpoint whose stat responses omit mtime."""

    async def stat(self, path: str) -> FileInfo | None:
        info = await super().stat(path)
        if info is None:
            return None
        return replace(info, mtime_ms=None)


async def test_same_content_not_rewritten_across_changesets_when_mtime_missing(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "media"
    _write(media / "Movies" / "A" / "old.mkv", b"video")
    library_id, endpoint_id = await _seed_movie_library(
        database, media, strm_options={"metadata_target": "source"}
    )
    await _add_movie(
        database,
        library_id,
        item_id="item_a",
        file_id="file_a",
        name="A",
        file_path="/A/old.mkv",
    )
    adapter = NoMtimeCountingLocalEndpoint(endpoint_id, media, "/")
    monkeypatch.setattr(
        changeset_service, "build_adapter", lambda endpoint: adapter
    )

    async with database.session_factory() as db:
        first = await changeset_service.create_changeset(
            db, library_id=library_id
        )
        first_id = first.id
        first_ops = await changeset_service.get_operations(db, first.id)
    nfo_op = next(op for op in first_ops if op.role == "movie_nfo")
    content = nfo_op.payload_json["content"]

    executor = await _executor_for(
        database, library_id, adapter, tmp_path / "backups"
    )
    await executor.apply(first_id)

    assert len(adapter.write_text_calls) == 1
    async with database.session_factory() as db:
        artifact = await db.get(
            TargetArtifact,
            (endpoint_id, "/Movies", nfo_op.target_path),
        )
    assert artifact is not None
    assert artifact.content_sha256 == canonical_text_digest(content)
    assert artifact.mtime_ms is None
    assert artifact.last_op_id == nfo_op.id

    with pytest.raises(AppError) as error:
        async with database.session_factory() as db:
            await changeset_service.create_changeset(
                db, library_id=library_id
            )
    assert error.value.code is ErrorCode.NO_CHANGES
    assert len(adapter.write_text_calls) == 1


class FakeOpenListEndpoint:
    """In-memory MediaEndpoint with OpenList capabilities (hash=False)."""

    def __init__(self, endpoint_id: str) -> None:
        self.endpoint_id = endpoint_id
        self.files: dict[str, tuple[bytes, int]] = {}
        self.dirs: set[str] = {"/"}
        self.list_calls: list[tuple[str, int]] = []
        self.stat_calls: list[str] = []
        self.read_bytes_calls: list[tuple[str, int]] = []
        self.hash_file_calls: list[str] = []
        self.write_text_calls: list[str] = []
        self.mkdir_calls: list[str] = []
        self.rename_calls: list[tuple[str, str]] = []
        self.move_calls: list[tuple[str, str]] = []
        self.delete_calls: list[str] = []

    @staticmethod
    def _parent(path: str) -> str:
        return path.rpartition("/")[0] or "/"

    def _ensure_dirs(self, path: str) -> None:
        chain: list[str] = []
        current = self._parent(path)
        while current not in self.dirs:
            chain.append(current)
            if current == "/":
                break
            current = self._parent(current)
        for directory in reversed(chain):
            self.dirs.add(directory)

    def add_dir(self, path: str) -> None:
        self._ensure_dirs(path)
        self.dirs.add(path)

    def add_file(
        self, path: str, data: bytes, mtime_ms: int = MTIME
    ) -> None:
        self._ensure_dirs(path)
        self.files[path] = (data, mtime_ms)

    async def capabilities(
        self, refresh: bool = False
    ) -> EndpointCapabilities:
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
            hash=False,
            playback_url=False,
            driver="openlist",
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
        if path not in self.dirs:
            raise FileNotFoundError(path)
        entries: list[FileInfo] = []
        for directory in sorted(self.dirs):
            if directory != "/" and self._parent(directory) == path:
                entries.append(
                    FileInfo(
                        path=directory,
                        size=0,
                        mtime_ms=MTIME,
                        is_dir=True,
                    )
                )
        for file_path, (data, mtime_ms) in sorted(self.files.items()):
            if self._parent(file_path) == path:
                entries.append(
                    FileInfo(
                        path=file_path,
                        size=len(data),
                        mtime_ms=mtime_ms,
                        is_dir=False,
                    )
                )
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
        if path in self.files:
            data, mtime_ms = self.files[path]
            return FileInfo(
                path=path, size=len(data), mtime_ms=mtime_ms, is_dir=False
            )
        if path in self.dirs:
            return FileInfo(
                path=path, size=0, mtime_ms=MTIME, is_dir=True
            )
        return None

    async def read_bytes(self, path: str, limit: int) -> bytes:
        self.read_bytes_calls.append((path, limit))
        if path not in self.files:
            raise FileNotFoundError(path)
        return self.files[path][0][:limit]

    async def mkdir(self, path: str) -> None:
        self.mkdir_calls.append(path)
        parent = self._parent(path)
        if parent not in self.dirs:
            raise FileNotFoundError(parent)
        self.dirs.add(path)

    async def rmdir(self, path: str) -> None:
        if path not in self.dirs:
            return
        if any(
            self._parent(child) == path
            for child in (*self.files, *self.dirs)
            if child != path
        ):
            raise OSError("directory not empty")
        self.dirs.discard(path)

    async def rename(self, source: str, target: str) -> None:
        self.rename_calls.append((source, target))
        self._move_file(source, target)

    async def move(self, source: str, target: str) -> None:
        self.move_calls.append((source, target))
        self._move_file(source, target)

    def _move_file(self, source: str, target: str) -> None:
        if source not in self.files:
            raise FileNotFoundError(source)
        parent = self._parent(target)
        if parent not in self.dirs:
            raise FileNotFoundError(parent)
        if target in self.files or target in self.dirs:
            raise FileExistsError(target)
        self.files[target] = self.files.pop(source)

    async def upload(
        self, local_path: Path, target: str, *, overwrite: bool = False
    ) -> None:
        data = await _read_file(local_path)
        self._write_file(target, data, overwrite=overwrite)

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        self.write_text_calls.append(target)
        self._write_file(target, content.encode("utf-8"), overwrite=overwrite)

    def _write_file(self, target: str, data: bytes, *, overwrite: bool) -> None:
        parent = self._parent(target)
        if parent not in self.dirs:
            raise FileNotFoundError(parent)
        if target in self.files and not overwrite:
            raise FileExistsError(target)
        self.files[target] = (data, MTIME)

    async def delete(self, path: str) -> None:
        self.delete_calls.append(path)
        if path not in self.files:
            raise FileNotFoundError(path)
        del self.files[path]

    async def hash_file(self, path: str) -> str | None:
        self.hash_file_calls.append(path)
        return None

    async def playback_url(self, path: str) -> str | None:
        del path
        return None

    async def aclose(self) -> None:
        return None


async def _read_file(path: Path) -> bytes:
    import asyncio

    return await asyncio.to_thread(path.read_bytes)


async def _seed_fake_openlist_library(
    database: Database,
    *,
    endpoint_id: str,
    library_id: str,
    strm_options: dict | None = None,
) -> None:
    async with database.session_factory() as db:
        db.add(
            Endpoint(
                id=endpoint_id,
                name=f"openlist-{endpoint_id}",
                kind="openlist",
                base_url="http://openlist.local",
                root_path="/",
            )
        )
        await db.flush()
        db.add(
            Library(
                id=library_id,
                name=f"lib-{endpoint_id}",
                endpoint_id=endpoint_id,
                root_path="/Movies",
                media_type="movie",
                write_concurrency=2,
                scan_options_json={"min_size_mb": 0},
                strm_options_json=strm_options or {},
            )
        )
        await db.commit()


async def _add_openlist_movie(
    database: Database,
    *,
    library_id: str,
    item_id: str,
    file_id: str,
    name: str,
    file_path: str,
    size: int,
) -> None:
    async with database.session_factory() as db:
        db.add(
            MediaItem(
                id=item_id,
                library_id=library_id,
                kind="movie",
                source_path=f"/{name}",
                parsed_title=name,
                year=2026,
                status="matched",
                metadata_json={"title": name, "year": 2026},
                confidence=90,
            )
        )
        await db.flush()
        db.add(
            MediaFile(
                id=file_id,
                item_id=item_id,
                path=file_path,
                role="video",
                size=size,
                mtime_ms=MTIME,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()


async def test_undo_never_downloads_target_on_openlist_like_endpoint(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeOpenListEndpoint("ep_openlist_like")
    video = b"v" * (2 * 1024 * 1024)
    old_nfo = b"<movie>old</movie>"
    fake.add_file("/Movies/A/old.mkv", video)
    fake.add_file("/Movies/A (2026)/movie.nfo", old_nfo)
    await _seed_fake_openlist_library(
        database,
        endpoint_id="ep_openlist_like",
        library_id="lib_openlist_like",
        strm_options={"metadata_target": "source"},
    )
    await _add_openlist_movie(
        database,
        library_id="lib_openlist_like",
        item_id="item_a",
        file_id="file_a",
        name="A",
        file_path="/A/old.mkv",
        size=len(video),
    )
    monkeypatch.setattr(
        changeset_service, "build_adapter", lambda endpoint: fake
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id="lib_openlist_like"
        )
        changeset_id = changeset.id
        operations = await changeset_service.get_operations(db, changeset_id)
    assert any(op.kind == "move" for op in operations)
    assert any(op.role == "movie_nfo" for op in operations)
    assert all(op.status == "pending" for op in operations)

    executor = await _executor_for(
        database, "lib_openlist_like", fake, tmp_path / "backups"
    )
    await executor.apply(changeset_id)

    assert fake.read_bytes_calls
    assert all(
        path == "/Movies/A (2026)/movie.nfo"
        for path, _limit in fake.read_bytes_calls
    )
    assert not any("old.mkv" in path for path, _limit in fake.read_bytes_calls)
    read_marker = len(fake.read_bytes_calls)
    hash_marker = len(fake.hash_file_calls)

    undo_executor = await _executor_for(
        database, "lib_openlist_like", fake, tmp_path / "backups"
    )
    await undo_executor.undo(changeset_id)

    assert fake.read_bytes_calls[read_marker:] == []
    assert fake.hash_file_calls[hash_marker:] == []
    assert fake.files["/Movies/A/old.mkv"][0] == video
    assert fake.files["/Movies/A (2026)/movie.nfo"][0] == old_nfo
    assert "/Movies/A (2026)/A (2026).mkv" not in fake.files
    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
        undone_ops = await changeset_service.get_operations(db, changeset_id)
    assert stored is not None and stored.status == "undone"
    assert all(op.status == "undone" for op in undone_ops)
    assert (await fake.capabilities()).hash is False


async def test_openlist_no_hash_full_plan_apply_undo_flow(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeOpenListEndpoint("ep_flow")
    video_a = b"a" * (2 * 1024 * 1024)
    video_b = b"b" * (1024 * 1024)
    fake.add_file("/Movies/A (2026)/old.mkv", video_a)
    fake.add_file("/Movies/B/old.mkv", video_b)
    await _seed_fake_openlist_library(
        database,
        endpoint_id="ep_flow",
        library_id="lib_flow",
        strm_options={"metadata_target": "source"},
    )
    await _add_openlist_movie(
        database,
        library_id="lib_flow",
        item_id="item_a",
        file_id="file_a",
        name="A",
        file_path="/A (2026)/old.mkv",
        size=len(video_a),
    )
    await _add_openlist_movie(
        database,
        library_id="lib_flow",
        item_id="item_b",
        file_id="file_b",
        name="B",
        file_path="/B/old.mkv",
        size=len(video_b),
    )
    monkeypatch.setattr(
        changeset_service, "build_adapter", lambda endpoint: fake
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db, library_id="lib_flow"
        )
        changeset_id = changeset.id
        operations = await changeset_service.get_operations(db, changeset_id)

    kinds = {op.kind for op in operations}
    assert {"rename", "move", "mkdir", "write_text"} <= kinds
    assert all(op.status == "pending" for op in operations)
    assert fake.read_bytes_calls == []
    assert fake.hash_file_calls == []

    executor = await _executor_for(
        database, "lib_flow", fake, tmp_path / "backups"
    )
    await executor.apply(changeset_id)

    assert fake.read_bytes_calls == []
    assert fake.hash_file_calls == []
    assert "/Movies/A (2026)/A (2026).mkv" in fake.files
    assert "/Movies/B (2026)/B (2026).mkv" in fake.files
    assert "/Movies/A (2026)/old.mkv" not in fake.files
    assert "/Movies/B/old.mkv" not in fake.files
    assert fake.rename_calls
    assert fake.move_calls

    undo_executor = await _executor_for(
        database, "lib_flow", fake, tmp_path / "backups"
    )
    await undo_executor.undo(changeset_id)

    assert fake.read_bytes_calls == []
    assert fake.hash_file_calls == []
    assert fake.files["/Movies/A (2026)/old.mkv"][0] == video_a
    assert fake.files["/Movies/B/old.mkv"][0] == video_b
    assert "/Movies/A (2026)/A (2026).mkv" not in fake.files
    assert "/Movies/B (2026)/B (2026).mkv" not in fake.files
    assert "/Movies/A (2026)/movie.nfo" not in fake.files
    assert "/Movies/B (2026)/movie.nfo" not in fake.files
    assert "/Movies/B (2026)" not in fake.dirs
    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
        undone_ops = await changeset_service.get_operations(db, changeset_id)
    assert stored is not None and stored.status == "undone"
    assert all(op.status == "undone" for op in undone_ops)
