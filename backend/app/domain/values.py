"""Immutable domain values shared by adapters, scanner and reconciler."""

import hashlib
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class FileInfo:
    path: str
    size: int
    mtime_ms: int | None = None
    hash: str | None = None
    is_dir: bool = False


def compute_fingerprint(
    library_id: str, normalized_path: str, size: int, mtime_ms: int
) -> str:
    payload = "\0".join([library_id, normalized_path, str(size), str(mtime_ms)])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def content_key(
    *,
    size: int,
    mtime_ms: int | None = None,
    hash_value: str | None = None,
    basename: str | None = None,
) -> str:
    if hash_value:
        return f"sha256:{hash_value}"
    if mtime_ms is not None:
        return f"size:{size}|mtime:{mtime_ms}"
    if basename:
        return f"size:{size}|name:{basename}"
    return f"size:{size}"
