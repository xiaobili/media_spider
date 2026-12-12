"""Local filesystem endpoint."""

import asyncio
import hashlib
import os
import shutil
import tempfile
from pathlib import Path

from app.adapters.base import (
    MAX_ENDPOINT_CONCURRENCY,
    DirPage,
    EndpointCapabilities,
)
from app.core.paths import ensure_path_within_root, join_logical_path, normalize_logical_path
from app.domain.values import FileInfo


class LocalEndpoint:
    def __init__(
        self,
        endpoint_id: str,
        base_url: str | Path,
        root_path: str = "/",
        *,
        follow_symlinks: bool = False,
    ) -> None:
        self.endpoint_id = endpoint_id
        self.base_url = Path(base_url)
        self.root_path = normalize_logical_path(root_path)
        self.follow_symlinks = follow_symlinks

    def _fs_path(self, path: str) -> Path:
        normalized = normalize_logical_path(path)
        ensure_path_within_root(normalized, self.root_path)
        return self.base_url / normalized.lstrip("/")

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
            concurrency_limit=MAX_ENDPOINT_CONCURRENCY,
        )

    def _list_dir_sync(
        self, path: str, page: int, page_size: int
    ) -> DirPage:
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")

        normalized = normalize_logical_path(path)
        directory = self._fs_path(normalized)
        entries: list[FileInfo] = []
        with os.scandir(directory) as iterator:
            for entry in iterator:
                if entry.is_symlink() and not self.follow_symlinks:
                    continue
                stat = entry.stat(follow_symlinks=self.follow_symlinks)
                is_dir = entry.is_dir(follow_symlinks=self.follow_symlinks)
                entries.append(
                    FileInfo(
                        path=join_logical_path(normalized, entry.name),
                        size=0 if is_dir else stat.st_size,
                        mtime_ms=stat.st_mtime_ns // 1_000_000,
                        is_dir=is_dir,
                    )
                )
        entries.sort(key=lambda item: item.path.casefold())
        total = len(entries)
        start = (page - 1) * page_size
        return DirPage(
            path=normalized,
            entries=tuple(entries[start : start + page_size]),
            page=page,
            page_size=page_size,
            total=total,
        )

    async def list_dir(
        self,
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> DirPage:
        # Local filesystem reads are always fresh; ``refresh`` exists for
        # remote endpoints with a directory cache.
        del refresh
        return await asyncio.to_thread(self._list_dir_sync, path, page, page_size)

    def _stat_sync(self, path: str) -> FileInfo | None:
        normalized = normalize_logical_path(path)
        fs_path = self._fs_path(normalized)
        try:
            if fs_path.is_symlink() and not self.follow_symlinks:
                return None
            stat = fs_path.stat() if self.follow_symlinks else fs_path.lstat()
        except FileNotFoundError:
            return None
        is_dir = fs_path.is_dir()
        return FileInfo(
            path=normalized,
            size=0 if is_dir else stat.st_size,
            mtime_ms=stat.st_mtime_ns // 1_000_000,
            is_dir=is_dir,
        )

    async def stat(self, path: str) -> FileInfo | None:
        return await asyncio.to_thread(self._stat_sync, path)

    def _read_bytes_sync(self, path: str, limit: int) -> bytes:
        if limit <= 0:
            raise ValueError("limit must be positive")
        fs_path = self._fs_path(path)
        with fs_path.open("rb") as handle:
            return handle.read(limit)

    async def read_bytes(self, path: str, limit: int) -> bytes:
        return await asyncio.to_thread(self._read_bytes_sync, path, limit)

    def _mkdir_sync(self, path: str) -> None:
        self._fs_path(path).mkdir(parents=True, exist_ok=True)

    async def mkdir(self, path: str) -> None:
        await asyncio.to_thread(self._mkdir_sync, path)

    def _rmdir_sync(self, path: str) -> None:
        self._fs_path(path).rmdir()

    async def rmdir(self, path: str) -> None:
        await asyncio.to_thread(self._rmdir_sync, path)

    def _rename_sync(self, source: str, target: str) -> None:
        source_path = self._fs_path(source)
        target_path = self._fs_path(target)
        if not source_path.exists():
            raise FileNotFoundError(source)
        if target_path.exists():
            raise FileExistsError(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        os.rename(source_path, target_path)

    async def rename(self, source: str, target: str) -> None:
        await asyncio.to_thread(self._rename_sync, source, target)

    async def move(self, source: str, target: str) -> None:
        await asyncio.to_thread(self._rename_sync, source, target)

    def _atomic_copy(self, local_path: Path, target: str) -> None:
        target_path = self._fs_path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            dir=target_path.parent, prefix=".mediaspider-", suffix=".tmp"
        )
        try:
            with os.fdopen(descriptor, "wb") as destination, local_path.open("rb") as source:
                shutil.copyfileobj(source, destination, length=1024 * 1024)
                destination.flush()
                os.fsync(destination.fileno())
            os.replace(temporary, target_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    async def upload(
        self, local_path: Path, target: str, *, overwrite: bool = False
    ) -> None:
        await asyncio.to_thread(self._atomic_copy, local_path, target)

    def _write_text_sync(self, target: str, content: str) -> None:
        target_path = self._fs_path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(
            dir=target_path.parent, prefix=".mediaspider-", suffix=".tmp"
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content.encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        await asyncio.to_thread(self._write_text_sync, target, content)

    def _delete_sync(self, path: str) -> None:
        fs_path = self._fs_path(path)
        if fs_path.is_dir():
            raise IsADirectoryError(path)
        fs_path.unlink()

    async def delete(self, path: str) -> None:
        await asyncio.to_thread(self._delete_sync, path)

    def _hash_file_sync(self, path: str) -> str | None:
        fs_path = self._fs_path(path)
        if not fs_path.is_file():
            return None
        digest = hashlib.sha256()
        with fs_path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()

    async def hash_file(self, path: str) -> str | None:
        return await asyncio.to_thread(self._hash_file_sync, path)

    async def playback_url(self, path: str) -> str | None:
        return None
