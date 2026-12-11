"""Logical path normalization and root containment checks.

All business-layer paths are POSIX, NFC, absolute (leading ``/``), and have no
trailing slash (except the root ``/``). ``.``, ``..``, empty segments,
backslashes, NUL and control characters are rejected. Common zero-width
format characters are allowed because they occur in real media filenames;
bidi controls remain rejected.
"""

import unicodedata


class InvalidPathError(ValueError):
    """Raised when a path is malformed or escapes its allowed root."""


# Zero-width joiners/spaces appear in filenames copied from chat apps, web
# pages and some cloud-drive clients. They are not path separators and keeping
# them lets the scanner address the real file on disk.
_ALLOWED_FORMAT_CHARS = frozenset(
    {
        "​",  # zero width space
        "‌",  # zero width non-joiner
        "‍",  # zero width joiner
        "⁠",  # word joiner
        "﻿",  # zero width no-break space / BOM
    }
)


def _reject_unsafe_characters(path: str) -> None:
    if "\x00" in path:
        raise InvalidPathError("path contains NUL")
    if "\\" in path:
        raise InvalidPathError("path contains backslash")
    for char in path:
        category = unicodedata.category(char)
        if category == "Cf" and char in _ALLOWED_FORMAT_CHARS:
            continue
        if category.startswith("C"):
            raise InvalidPathError(f"path contains control character: {char!r}")


def normalize_logical_path(path: str) -> str:
    if not isinstance(path, str) or path == "":
        raise InvalidPathError("path is empty")
    _reject_unsafe_characters(path)

    normalized = unicodedata.normalize("NFC", path)
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if normalized != "/" and normalized.endswith("/"):
        normalized = normalized[:-1]

    segments = [] if normalized == "/" else normalized.split("/")[1:]
    if any(segment == "" for segment in segments):
        raise InvalidPathError("path contains an empty segment")
    if any(segment in (".", "..") for segment in segments):
        raise InvalidPathError("path contains a relative segment")

    return "/" + "/".join(segments) if segments else "/"


def join_logical_path(*parts: str) -> str:
    cleaned = [part.strip("/") for part in parts if part not in ("", "/")]
    if not cleaned:
        return "/"
    return normalize_logical_path("/" + "/".join(cleaned))


def is_path_within_root(path: str, root: str) -> bool:
    normalized_path = normalize_logical_path(path)
    normalized_root = normalize_logical_path(root)
    if normalized_root == "/":
        return True
    return normalized_path == normalized_root or normalized_path.startswith(normalized_root + "/")


def ensure_path_within_root(path: str, root: str) -> str:
    normalized = normalize_logical_path(path)
    if not is_path_within_root(normalized, root):
        raise InvalidPathError(f"path {normalized} is outside root {root}")
    return normalized


def path_inside(path: str, root: str) -> str:
    """Return ``path`` relative to ``root`` without a leading slash."""
    normalized_path = ensure_path_within_root(path, root)
    normalized_root = normalize_logical_path(root)
    if normalized_path == normalized_root:
        return ""
    if normalized_root == "/":
        return normalized_path[1:]
    return normalized_path[len(normalized_root) + 1 :]
