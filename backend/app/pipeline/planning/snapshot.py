"""Preloaded, in-memory directory snapshot for planning and preflight."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import replace

from app.core.errors import AppError
from app.core.paths import join_logical_path, normalize_logical_path
from app.domain.target import TargetContext
from app.domain.values import FileInfo
from app.pipeline.planning.endpoints import EndpointResolver

DIR_LIST_PAGE_SIZE = 1000


def _looks_missing(exc: AppError) -> bool:
    """Whether a failed directory listing means the directory does not exist."""
    message = exc.message.casefold()
    return any(token in message for token in ("not found", "不存在", "no such file"))


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


def _parent_and_name(path: str) -> tuple[str, str]:
    if path == "/":
        return "/", ""
    parent, _, name = path.rpartition("/")
    return parent or "/", name


class DirectorySnapshot:
    """Results of listing planning directories once per (context, directory).

    Each directory maps to its entries when available, including an empty
    tuple when the directory does not exist yet, or ``None`` when it could not
    be read. ``exists`` and ``entries`` preserve that distinction so callers
    never treat an unavailable endpoint as an empty directory.
    """

    def __init__(self) -> None:
        self._entries: dict[
            tuple[TargetContext, str], tuple[FileInfo, ...] | None
        ] = {}
        self._missing: set[tuple[TargetContext, str]] = set()

    @classmethod
    async def preload(
        cls,
        resolver: EndpointResolver,
        dirs_by_context: Mapping[TargetContext, set[str]],
        *,
        concurrency: int = 8,
    ) -> DirectorySnapshot:
        snapshot = cls()
        unique: dict[tuple[TargetContext, str], None] = {}
        for context, directories in dirs_by_context.items():
            for directory in directories:
                unique[(context, normalize_logical_path(directory))] = None
        if not unique:
            return snapshot

        semaphore = asyncio.Semaphore(max(1, concurrency))

        async def load(context: TargetContext, directory: str) -> None:
            async with semaphore:
                entries, missing = await snapshot._load_directory(
                    resolver, context, directory
                )
            key = (context, directory)
            snapshot._entries[key] = entries
            if missing:
                snapshot._missing.add(key)

        await asyncio.gather(
            *(load(context, directory) for context, directory in unique)
        )
        return snapshot

    async def _load_directory(
        self,
        resolver: EndpointResolver,
        context: TargetContext,
        directory: str,
    ) -> tuple[tuple[FileInfo, ...] | None, bool]:
        try:
            adapter, _, _ = await resolver.resolve(context)
            adapter_dir = resolver.adapter_path(context, directory)
        except (OSError, AppError):
            return None, False

        entries: list[FileInfo] = []
        page = 1
        try:
            while True:
                result = await adapter.list_dir(
                    adapter_dir, page=page, page_size=DIR_LIST_PAGE_SIZE
                )
                for entry in result.entries:
                    name = _basename(entry.path)
                    logical_path = (
                        join_logical_path(directory, name) if name else directory
                    )
                    entries.append(replace(entry, path=logical_path))
                if not result.entries or len(entries) >= result.total:
                    return tuple(entries), False
                page += 1
        except FileNotFoundError:
            return (), True
        except AppError as exc:
            if _looks_missing(exc):
                return (), True
            return None, False
        except OSError:
            return None, False

    def entries(
        self, context: TargetContext, directory: str
    ) -> tuple[FileInfo, ...] | None:
        normalized = normalize_logical_path(directory)
        return self._entries.get((context, normalized))

    def exists(self, context: TargetContext, path: str) -> bool | None:
        normalized = normalize_logical_path(path)
        parent, name = _parent_and_name(normalized)
        if not name:
            own_key = (context, normalized)
            if own_key in self._entries:
                if self._entries[own_key] is None:
                    return None
                return own_key not in self._missing
            return None
        parent_key = (context, parent)
        if parent_key in self._entries:
            parent_entries = self._entries[parent_key]
            if parent_entries is None:
                return None
            return any(entry.path == normalized for entry in parent_entries)
        own_key = (context, normalized)
        if own_key in self._entries:
            if self._entries[own_key] is None:
                return None
            return own_key not in self._missing
        return None

    def info(self, context: TargetContext, path: str) -> FileInfo | None:
        normalized = normalize_logical_path(path)
        parent, name = _parent_and_name(normalized)
        if not name:
            return None
        parent_entries = self._entries.get((context, parent))
        if parent_entries is None:
            return None
        for entry in parent_entries:
            if entry.path == normalized:
                return entry
        return None
