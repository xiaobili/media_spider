import unicodedata

import pytest
from app.core.paths import (
    InvalidPathError,
    ensure_path_within_root,
    is_path_within_root,
    join_logical_path,
    normalize_logical_path,
    path_inside,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/TV/Show", "/TV/Show"),
        ("TV/Show", "/TV/Show"),
        ("/TV/Show/", "/TV/Show"),
        ("/", "/"),
    ],
)
def test_normalize_logical_path(raw: str, expected: str) -> None:
    assert normalize_logical_path(raw) == expected


def test_normalize_uses_nfc() -> None:
    decomposed = "/Café/Show"

    normalized = normalize_logical_path(decomposed)

    assert normalized == "/Café/Show"
    assert unicodedata.is_normalized("NFC", normalized)


@pytest.mark.parametrize(
    "char",
    ["​", "‌", "‍", "⁠", "﻿"],
)
def test_normalize_allows_common_zero_width_format_characters(char: str) -> None:
    raw = f"/TV/Show{char}Name/e01.mkv"

    assert normalize_logical_path(raw) == raw


@pytest.mark.parametrize(
    "char",
    ["‎", "‏", "‪", "‮", "⁦", "⁩"],
)
def test_normalize_rejects_bidi_controls(char: str) -> None:
    with pytest.raises(InvalidPathError):
        normalize_logical_path(f"/TV/Show{char}Name/e01.mkv")


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "\\TV\\Show",
        "/TV//Show",
        "/TV/../Show",
        "/../etc/passwd",
        "/TV/./Show",
        "/TV/\x00Show",
        "/TV/\nShow",
    ],
)
def test_normalize_rejects_unsafe_paths(raw: str) -> None:
    with pytest.raises(InvalidPathError):
        normalize_logical_path(raw)


def test_join_logical_path() -> None:
    assert join_logical_path("/", "TV", "Show") == "/TV/Show"
    assert join_logical_path("/TV", "/Show/") == "/TV/Show"
    assert join_logical_path("/", "") == "/"


def test_path_within_root() -> None:
    assert is_path_within_root("/TV/Show", "/TV")
    assert is_path_within_root("/TV", "/TV")
    assert not is_path_within_root("/TV2/Show", "/TV")
    assert is_path_within_root("/anything", "/")


def test_ensure_path_within_root_raises() -> None:
    with pytest.raises(InvalidPathError):
        ensure_path_within_root("/Movies/X", "/TV")


def test_path_inside_relative() -> None:
    assert path_inside("/TV/Show/file.mkv", "/TV/Show") == "file.mkv"
    assert path_inside("/TV/Show/Season 01/e01.mkv", "/TV/Show") == "Season 01/e01.mkv"
    assert path_inside("/TV/Show", "/TV") == "Show"
