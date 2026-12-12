from pathlib import Path
from typing import Any

import pytest
from app.adapters.local import LocalEndpoint
from app.pipeline.scanner import Scanner, ScanOptions, companion_role, logical_path


@pytest.fixture
def media(tmp_path: Path) -> Path:
    root = tmp_path / "media"
    (root / "Show" / "Season 01").mkdir(parents=True)
    (root / "Show" / "Sample").mkdir()
    (root / "Show" / "01.mkv").write_bytes(b"v" * 2048)
    (root / "Show" / "01.srt").write_text("sub", encoding="utf-8")
    (root / "Show" / "poster.jpg").write_bytes(b"jpg")
    (root / "Show" / ".hidden.mkv").write_bytes(b"v")
    (root / "Show" / "readme.pdf").write_text("pdf", encoding="utf-8")
    (root / "Show" / "Sample" / "sample.mkv").write_bytes(b"v")
    (root / "Show" / "Season 01" / "S01E01.mkv").write_bytes(b"v")
    return root


@pytest.fixture
def endpoint(media: Path) -> LocalEndpoint:
    return LocalEndpoint("ep_local", media)


async def test_scan_filters_files(endpoint: LocalEndpoint) -> None:
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0))

    result = await scanner.scan("/Show")

    names = {path.rpartition("/")[2] for path in result.files}
    assert names == {"01.mkv", "01.srt", "poster.jpg", "S01E01.mkv"}
    assert result.videos == {"/Show/01.mkv", "/Show/Season 01/S01E01.mkv"}
    assert "/Show" in result.ok_dirs
    assert "/Show/Season 01" in result.ok_dirs
    assert "/Show/Sample" not in result.ok_dirs
    assert result.failed_dirs == frozenset()


async def test_scan_skips_small_videos(endpoint: LocalEndpoint) -> None:
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=1))

    result = await scanner.scan("/Show")

    assert result.videos == frozenset()


async def test_scan_allows_zero_width_space_in_filename(
    endpoint: LocalEndpoint, media: Path
) -> None:
    name = "Movie​Name.mkv"
    (media / "Show" / name).write_bytes(b"v" * 2048)
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0))

    result = await scanner.scan("/Show")

    assert f"/Show/{name}" in result.videos


async def test_scan_paginates(endpoint: LocalEndpoint) -> None:
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0), page_size=1)

    result = await scanner.scan("/Show")

    assert "/Show/01.mkv" in result.files
    assert "/Show/Season 01/S01E01.mkv" in result.files


async def test_scan_refreshes_directory_listings(endpoint: LocalEndpoint) -> None:
    original = endpoint.list_dir
    flags: list[bool] = []

    async def recording(
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> Any:
        flags.append(refresh)
        return await original(path, page=page, page_size=page_size, refresh=refresh)

    endpoint.list_dir = recording  # type: ignore[method-assign]
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0))

    result = await scanner.scan("/Show")

    assert flags and all(flags)
    assert "/Show/01.mkv" in result.videos


async def test_failed_directory_is_marked(endpoint: LocalEndpoint) -> None:
    original = endpoint.list_dir

    async def flaky(
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> Any:
        if path == "/Show/Season 01":
            raise OSError("listing failed")
        return await original(path, page=page, page_size=page_size, refresh=refresh)

    endpoint.list_dir = flaky  # type: ignore[method-assign]
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0))

    result = await scanner.scan("/Show")

    assert result.failed_dirs == frozenset({"/Show/Season 01"})
    assert "/Show/01.mkv" in result.files
    assert "/Show/Season 01/S01E01.mkv" not in result.files


async def test_depth_limit(endpoint: LocalEndpoint) -> None:
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0, max_depth=1))

    result = await scanner.scan("/Show")

    assert "/Show/01.mkv" in result.files
    assert "/Show/Season 01/S01E01.mkv" not in result.files


async def test_custom_ignore_patterns(endpoint: LocalEndpoint) -> None:
    scanner = Scanner(endpoint, ScanOptions(min_size_mb=0, ignore_patterns=("Season",)))

    result = await scanner.scan("/Show")

    assert "/Show/Season 01/S01E01.mkv" not in result.files


def test_companion_roles() -> None:
    assert companion_role("/Show/01.srt") == "subtitle"
    assert companion_role("/Show/movie.nfo") == "nfo"
    assert companion_role("/Show/poster.jpg") == "poster"
    assert companion_role("/Show/fanart.jpg") == "fanart"
    assert companion_role("/Show/other.jpg") == "other"


def test_logical_path() -> None:
    assert logical_path("/media/TV/Show/e01.mkv", "/media/TV") == "/Show/e01.mkv"
    assert logical_path("/media/TV", "/media/TV") == "/"
