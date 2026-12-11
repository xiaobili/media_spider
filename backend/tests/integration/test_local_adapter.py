import hashlib
import os
from pathlib import Path

import pytest
from app.adapters.base import build_endpoint_path
from app.adapters.local import LocalEndpoint
from app.core.paths import InvalidPathError


@pytest.fixture
def base(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    (root / "Show").mkdir(parents=True)
    (root / "a.txt").write_text("abc", encoding="utf-8")
    (root / "Show" / "e01.mkv").write_bytes(b"video")
    return root


@pytest.fixture
def endpoint(base: Path) -> LocalEndpoint:
    return LocalEndpoint("ep_local", base)


async def test_capabilities(endpoint: LocalEndpoint) -> None:
    capabilities = await endpoint.capabilities()

    assert capabilities.driver == "local"
    assert capabilities.list and capabilities.stat and capabilities.mkdir
    assert capabilities.hash is True
    assert capabilities.playback_url is False
    assert capabilities.concurrency_limit == 16


async def test_list_dir_sorted_and_paginated(endpoint: LocalEndpoint) -> None:
    first = await endpoint.list_dir("/", page=1, page_size=1)
    second = await endpoint.list_dir("/", page=2, page_size=1)

    assert first.total == 2
    assert [entry.path for entry in first.entries] == ["/a.txt"]
    assert first.entries[0].size == 3
    assert isinstance(first.entries[0].mtime_ms, int)
    assert [entry.path for entry in second.entries] == ["/Show"]
    assert second.entries[0].is_dir is True


async def test_list_dir_allows_zero_width_space_in_filenames(
    endpoint: LocalEndpoint, base: Path
) -> None:
    name = "Movie​Name.mkv"
    (base / name).write_bytes(b"video")

    page = await endpoint.list_dir("/")

    assert f"/{name}" in [entry.path for entry in page.entries]


async def test_list_dir_rejects_bad_pagination(endpoint: LocalEndpoint) -> None:
    with pytest.raises(ValueError):
        await endpoint.list_dir("/", page=0)
    with pytest.raises(ValueError):
        await endpoint.list_dir("/", page_size=0)


async def test_stat_file_and_directory(endpoint: LocalEndpoint) -> None:
    directory = await endpoint.stat("/Show")
    file = await endpoint.stat("/Show/e01.mkv")
    missing = await endpoint.stat("/nope")

    assert directory is not None and directory.is_dir is True and directory.size == 0
    assert file is not None and file.is_dir is False and file.size == 5
    assert missing is None


async def test_mkdir_is_idempotent(endpoint: LocalEndpoint) -> None:
    await endpoint.mkdir("/New/Season 01")
    await endpoint.mkdir("/New/Season 01")

    assert (endpoint.base_url / "New" / "Season 01").is_dir()


async def test_rename_and_move(endpoint: LocalEndpoint, base: Path) -> None:
    await endpoint.rename("/a.txt", "/b.txt")
    await endpoint.move("/b.txt", "/Show/moved.txt")

    assert not (base / "a.txt").exists()
    assert (base / "Show" / "moved.txt").read_text(encoding="utf-8") == "abc"


async def test_rename_does_not_overwrite(endpoint: LocalEndpoint, base: Path) -> None:
    (base / "existing.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        await endpoint.rename("/a.txt", "/existing.txt")


async def test_write_text_is_atomic(endpoint: LocalEndpoint, base: Path) -> None:
    await endpoint.write_text("/Show/new.nfo", "<movie />")

    assert (base / "Show" / "new.nfo").read_text(encoding="utf-8") == "<movie />"
    assert not list((base / "Show").glob(".mediaspider-*"))


async def test_upload(endpoint: LocalEndpoint, base: Path, tmp_path: Path) -> None:
    source = tmp_path / "poster.jpg"
    source.write_bytes(b"jpeg")

    await endpoint.upload(source, "/Show/poster.jpg")

    assert (base / "Show" / "poster.jpg").read_bytes() == b"jpeg"


async def test_delete_file_but_not_directory(endpoint: LocalEndpoint, base: Path) -> None:
    await endpoint.delete("/a.txt")

    assert not (base / "a.txt").exists()
    with pytest.raises(IsADirectoryError):
        await endpoint.delete("/Show")


async def test_hash_file(endpoint: LocalEndpoint) -> None:
    digest = await endpoint.hash_file("/a.txt")

    assert digest == hashlib.sha256(b"abc").hexdigest()
    assert await endpoint.hash_file("/Show") is None


async def test_read_bytes_with_limit(endpoint: LocalEndpoint) -> None:
    assert await endpoint.read_bytes("/a.txt", limit=2) == b"ab"


async def test_path_traversal_is_rejected(endpoint: LocalEndpoint) -> None:
    with pytest.raises(InvalidPathError):
        await endpoint.list_dir("/../etc")
    with pytest.raises(InvalidPathError):
        await endpoint.stat("/Show/../../etc/passwd")


async def test_root_path_containment(base: Path, tmp_path: Path) -> None:
    (base / "TV" / "Show").mkdir(parents=True)
    (base / "TV" / "Show" / "e01.mkv").write_bytes(b"x")
    endpoint = LocalEndpoint("ep_tv", base, root_path="/TV")

    page = await endpoint.list_dir("/TV/Show")
    assert [entry.path for entry in page.entries] == ["/TV/Show/e01.mkv"]

    with pytest.raises(InvalidPathError):
        await endpoint.list_dir("/Movies")


async def test_symlinks_are_skipped_by_default(base: Path) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symlinks not supported")
    target = base / "a.txt"
    (base / "link.txt").symlink_to(target)
    endpoint = LocalEndpoint("ep_local", base)

    page = await endpoint.list_dir("/")

    assert all(entry.path != "/link.txt" for entry in page.entries)
    assert await endpoint.stat("/link.txt") is None


def test_build_endpoint_path() -> None:
    assert build_endpoint_path("/", "/TV", "/Show/e01.mkv") == "/TV/Show/e01.mkv"
    assert build_endpoint_path("/data", "/TV", "/Show") == "/data/TV/Show"


async def test_rmdir(endpoint: LocalEndpoint, base: Path) -> None:
    (base / "Empty").mkdir()
    (base / "Full").mkdir()
    (base / "Full" / "x.txt").write_text("x", encoding="utf-8")

    await endpoint.rmdir("/Empty")
    assert not (base / "Empty").exists()

    with pytest.raises(OSError):
        await endpoint.rmdir("/Full")
    with pytest.raises(FileNotFoundError):
        await endpoint.rmdir("/Missing")
