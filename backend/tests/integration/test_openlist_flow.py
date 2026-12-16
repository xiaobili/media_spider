import json
import urllib.parse
from pathlib import Path

import httpx
import respx
from app.adapters.base import close_adapter
from app.adapters.openlist import OpenListEndpoint
from app.core.crypto import SecretCipher
from app.core.secrets import set_secret_key
from app.db.models import Endpoint, Library, MediaFile, MediaItem, Run
from app.db.session import Database
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services.backup_service import BackupStore
from app.services.changeset_service import create_changeset, get_operations
from app.services.endpoint_service import build_adapter
from app.services.scan_service import ScanService
from sqlalchemy import select

MODIFIED = "2023-11-14T22:13:20Z"


def _response(code: int = 200, data=None, message: str = "") -> httpx.Response:
    return httpx.Response(200, json={"code": code, "message": message, "data": data})


class FakeOpenList:
    def __init__(self) -> None:
        self.fs: dict[str, dict] = {"/": {"is_dir": True}}
        self.raw_paths: list[str] = []
        for directory in ("/TV", "/TV/Show", "/TV/Show/Season 01"):
            self.add_dir(directory)

    def add_dir(self, path: str) -> None:
        self.fs[path] = {"is_dir": True}

    def add_file(self, path: str, data: bytes) -> None:
        self.fs[path] = {"is_dir": False, "data": data, "size": len(data)}

    def children(self, path: str) -> list[str]:
        prefix = "/" if path == "/" else path.rstrip("/") + "/"
        result = []
        for candidate in self.fs:
            if candidate == path or not candidate.startswith(prefix):
                continue
            remainder = candidate[len(prefix) :]
            if "/" not in remainder:
                result.append(candidate)
        return sorted(result)

    def content(self, path: str) -> list[dict]:
        items = []
        for child in self.children(path):
            entry = self.fs[child]
            items.append(
                {
                    "name": child.rpartition("/")[2],
                    "is_dir": entry["is_dir"],
                    "size": 0 if entry["is_dir"] else entry["size"],
                    "modified": MODIFIED,
                }
            )
        return items

    def _move(self, source: str, target: str) -> None:
        moved = {}
        for path in list(self.fs):
            if path == source or path.startswith(source + "/"):
                suffix = path[len(source) :]
                moved[target + suffix] = self.fs.pop(path)
        self.fs.update(moved)

    # ----------------------------------------------------------------- routes

    def list_route(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        path = body["path"]
        if path not in self.fs or not self.fs[path]["is_dir"]:
            return _response(code=500, message="object not found")
        content = self.content(path)
        page = int(body.get("page", 1))
        per_page = int(body.get("per_page", 200))
        start = (page - 1) * per_page
        return _response(
            data={"content": content[start : start + per_page], "total": len(content)}
        )

    def get_route(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        path = body["path"]
        if path not in self.fs:
            return _response(code=500, message="object not found")
        entry = self.fs[path]
        return _response(
            data={
                "name": path.rpartition("/")[2],
                "is_dir": entry["is_dir"],
                "size": 0 if entry["is_dir"] else entry["size"],
                "modified": MODIFIED,
                "raw_url": "/d?path=" + urllib.parse.quote(path),
            }
        )

    def raw_route(self, request: httpx.Request) -> httpx.Response:
        path = request.url.params["path"]
        self.raw_paths.append(path)
        entry = self.fs[path]
        return httpx.Response(200, content=entry["data"])

    def mkdir_route(self, request: httpx.Request) -> httpx.Response:
        path = json.loads(request.content)["path"]
        if path in self.fs:
            return _response(code=500, message="file exists")
        self.add_dir(path)
        return _response()

    def rename_route(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        source = body["path"]
        target = source.rpartition("/")[0] + "/" + body["name"]
        if target in self.fs:
            return _response(code=500, message="当前目录有重名文件")
        self._move(source, target)
        return _response()

    def move_route(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        for name in body["names"]:
            source = body["src_dir"].rstrip("/") + "/" + name
            target = body["dst_dir"].rstrip("/") + "/" + name
            if target in self.fs:
                return _response(code=500, message="file exists")
            self._move(source, target)
        return _response()

    def put_route(self, request: httpx.Request) -> httpx.Response:
        path = urllib.parse.unquote(request.headers["file-path"])
        overwrite = request.headers.get("overwrite", "false").lower() == "true"
        if path in self.fs and not overwrite:
            return _response(code=403, message="file exists")
        self.fs[path] = {
            "is_dir": False,
            "data": request.content,
            "size": len(request.content),
        }
        return _response()

    def remove_route(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        for name in body["names"]:
            path = body["dir"].rstrip("/") + "/" + name
            entry = self.fs.get(path)
            if entry is None:
                continue
            if entry["is_dir"]:
                if self.children(path):
                    return _response(code=500, message="directory not empty")
                del self.fs[path]
            else:
                del self.fs[path]
        return _response()


def register(fake: FakeOpenList) -> None:
    respx.post("http://openlist.local/api/fs/list").mock(side_effect=fake.list_route)
    respx.post("http://openlist.local/api/fs/get").mock(side_effect=fake.get_route)
    respx.get(url__regex=r"http://openlist\.local/d\?path=.*").mock(
        side_effect=fake.raw_route
    )
    respx.post("http://openlist.local/api/fs/mkdir").mock(side_effect=fake.mkdir_route)
    respx.post("http://openlist.local/api/fs/rename").mock(side_effect=fake.rename_route)
    respx.post("http://openlist.local/api/fs/move").mock(side_effect=fake.move_route)
    respx.put("http://openlist.local/api/fs/put").mock(side_effect=fake.put_route)
    respx.post("http://openlist.local/api/fs/remove").mock(
        side_effect=fake.remove_route
    )


async def make_executor(
    database: Database,
    library: Library,
    endpoint: Endpoint,
    backup_dir: Path,
) -> tuple[ChangesetExecutor, object]:
    adapter = build_adapter(endpoint)
    executor = ChangesetExecutor(
        database,
        library,
        endpoint,
        adapter,
        BackupStore(database, backup_dir),
        WriteCoordinator(),
    )
    return executor, adapter


@respx.mock
async def test_openlist_scan_plan_apply_undo(tmp_path: Path) -> None:
    fake = FakeOpenList()
    fake.add_file("/TV/Show/Season 01/e01.mkv", b"episode-1")
    fake.add_file("/TV/Show/Season 01/e01.srt", b"subtitle")
    fake.add_file("/TV/Show/Season 01/e02.mkv", b"episode-2")
    register(fake)

    set_secret_key("test-secret")
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'openlist.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="openlist",
                kind="openlist",
                base_url="http://openlist.local",
                root_path="/",
                credentials_enc=SecretCipher("test-secret").encrypt(
                    json.dumps({"token": "token"})
                ),
            )
            db.add(endpoint)
            await db.flush()
            library = Library(
                name="TV",
                endpoint_id=endpoint.id,
                root_path="/TV",
                media_type="tv",
                write_concurrency=2,
                scan_options_json={"min_size_mb": 0},
            )
            db.add(library)
            await db.commit()
            run = Run(library_id=library.id, status="running", scan_mode="incremental")
            db.add(run)
            await db.commit()
            await ScanService(db).execute(run, library, endpoint)
            changeset = await create_changeset(db, library_id=library.id)
            operations = await get_operations(db, changeset.id)
            assert any(op.role == "video" for op in operations)
            assert any(op.role == "subtitle" for op in operations)

        executor, adapter = await make_executor(
            database, library, endpoint, tmp_path / "backups"
        )
        try:
            await executor.apply(changeset.id)
        finally:
            await close_adapter(adapter)

        assert "/TV/Show/Season 01/Show - S01E01.mkv" in fake.fs
        assert "/TV/Show/Season 01/Show - S01E01.srt" in fake.fs
        assert "/TV/Show/Season 01/Show - S01E02.mkv" in fake.fs
        assert "/TV/Show/Season 01/e01.mkv" not in fake.fs

        async with database.session_factory() as db:
            episodes = list(
                await db.scalars(
                    select(MediaItem).where(
                        MediaItem.library_id == library.id,
                        MediaItem.kind == "episode",
                    )
                )
            )
            files = list(
                await db.scalars(
                    select(MediaFile)
                    .join(MediaItem, MediaFile.item_id == MediaItem.id)
                    .where(MediaItem.library_id == library.id)
                )
            )
        assert {episode.source_path for episode in episodes} == {
            "/Show/Season 01/Show - S01E01.mkv",
            "/Show/Season 01/Show - S01E02.mkv",
        }
        assert any(file.path.endswith("Show - S01E01.srt") for file in files)
        assert all(episode.status == "applied" for episode in episodes)

        executor, adapter = await make_executor(
            database, library, endpoint, tmp_path / "backups"
        )
        try:
            await executor.undo(changeset.id)
        finally:
            await close_adapter(adapter)

        assert "/TV/Show/Season 01/e01.mkv" in fake.fs
        assert "/TV/Show/Season 01/e01.srt" in fake.fs
        assert "/TV/Show/Season 01/Show - S01E01.mkv" not in fake.fs
        async with database.session_factory() as db:
            restored = await db.get(type(changeset), changeset.id)
        assert restored is not None and restored.status == "undone"
        assert fake.raw_paths == []
    finally:
        await database.dispose()


@respx.mock
async def test_openlist_no_hash_write_text_apply_undo_never_downloads(
    tmp_path: Path,
) -> None:
    fake = FakeOpenList()
    fake.add_dir("/Movies")
    fake.add_dir("/Movies/A")
    fake.add_file("/Movies/A/old.mkv", b"v" * (2 * 1024 * 1024))
    register(fake)

    set_secret_key("test-secret")
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'openlist-hash.db'}")
    await database.create_all()
    try:
        async with database.session_factory() as db:
            endpoint = Endpoint(
                name="openlist-nohash",
                kind="openlist",
                base_url="http://openlist.local",
                root_path="/",
                credentials_enc=SecretCipher("test-secret").encrypt(
                    json.dumps({"token": "token"})
                ),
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
                strm_options_json={"metadata_target": "source"},
            )
            db.add(library)
            await db.flush()
            item = MediaItem(
                library_id=library.id,
                kind="movie",
                source_path="/A",
                parsed_title="A",
                year=2026,
                status="matched",
                metadata_json={"title": "A", "year": 2026},
                confidence=90,
            )
            db.add(item)
            await db.flush()
            db.add(
                MediaFile(
                    item_id=item.id,
                    path="/A/old.mkv",
                    role="video",
                    size=2 * 1024 * 1024,
                    mtime_ms=1_700_000_000_000,
                    last_seen_at="2026-01-01T00:00:00.000Z",
                )
            )
            await db.commit()
            changeset = await create_changeset(db, library_id=library.id)
            operations = await get_operations(db, changeset.id)
            assert {op.kind for op in operations} >= {"mkdir", "move", "write_text"}

        executor, adapter = await make_executor(
            database, library, endpoint, tmp_path / "backups"
        )
        try:
            capabilities = await adapter.capabilities(refresh=False)
            assert capabilities.hash is False
            await executor.apply(changeset.id)
        finally:
            await close_adapter(adapter)

        assert "/Movies/A (2026)/A (2026).mkv" in fake.fs
        assert "/Movies/A (2026)/movie.nfo" in fake.fs
        assert "/Movies/A/old.mkv" not in fake.fs
        assert fake.raw_paths == []

        executor, adapter = await make_executor(
            database, library, endpoint, tmp_path / "backups"
        )
        try:
            await executor.undo(changeset.id)
        finally:
            await close_adapter(adapter)

        assert "/Movies/A/old.mkv" in fake.fs
        assert "/Movies/A (2026)/A (2026).mkv" not in fake.fs
        assert "/Movies/A (2026)/movie.nfo" not in fake.fs
        assert fake.raw_paths == []
        async with database.session_factory() as db:
            restored = await db.get(type(changeset), changeset.id)
        assert restored is not None and restored.status == "undone"
    finally:
        await database.dispose()


def test_build_adapter_reads_openlist_tuning() -> None:
    set_secret_key("test-secret")
    credentials = SecretCipher("test-secret").encrypt(
        json.dumps(
            {
                "token": "t",
                "poll_interval": "0.2",
                "consistency_timeout": "12",
            }
        )
    )
    endpoint = Endpoint(
        id="ep_tuning",
        name="openlist",
        kind="openlist",
        base_url="http://openlist.local",
        root_path="/",
        credentials_enc=credentials,
    )

    adapter = build_adapter(endpoint)

    assert isinstance(adapter, OpenListEndpoint)
    assert adapter.concurrency_limit == 16
    assert adapter.poll_interval == 0.2
    assert adapter.consistency_timeout == 12.0


def test_build_adapter_falls_back_on_invalid_tuning() -> None:
    set_secret_key("test-secret")
    credentials = SecretCipher("test-secret").encrypt(
        json.dumps(
            {
                "token": "t",
                "poll_interval": "-1",
            }
        )
    )
    endpoint = Endpoint(
        id="ep_tuning_bad",
        name="openlist",
        kind="openlist",
        base_url="http://openlist.local",
        root_path="/",
        credentials_enc=credentials,
    )

    adapter = build_adapter(endpoint)

    assert isinstance(adapter, OpenListEndpoint)
    assert adapter.concurrency_limit == 16
    assert adapter.poll_interval == 1.0
