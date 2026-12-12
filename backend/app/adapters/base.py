"""Endpoint protocol shared by local and OpenList adapters."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from app.core.paths import join_logical_path
from app.domain.values import FileInfo

# Mirrors the ``libraries.write_concurrency`` bound (1-16). The media library
# owns the user-facing concurrency knob; endpoint capabilities only provide a
# hard ceiling so several libraries sharing one endpoint cannot exceed it.
MAX_ENDPOINT_CONCURRENCY = 16


@dataclass(frozen=True, slots=True)
class EndpointCapabilities:
    list: bool
    stat: bool
    mkdir: bool
    rename: bool
    move: bool
    upload: bool
    write_text: bool
    delete: bool
    hash: bool
    playback_url: bool
    driver: str
    concurrency_limit: int = MAX_ENDPOINT_CONCURRENCY


@dataclass(frozen=True, slots=True)
class DirPage:
    path: str
    entries: tuple[FileInfo, ...]
    page: int
    page_size: int
    total: int


class MediaEndpoint(Protocol):
    endpoint_id: str

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities: ...

    async def list_dir(
        self, path: str, page: int = 1, page_size: int = 200, *, refresh: bool = False
    ) -> DirPage: ...

    async def stat(self, path: str) -> FileInfo | None: ...

    async def read_bytes(self, path: str, limit: int) -> bytes: ...

    async def mkdir(self, path: str) -> None: ...

    async def rmdir(self, path: str) -> None: ...

    async def rename(self, source: str, target: str) -> None: ...

    async def move(self, source: str, target: str) -> None: ...

    async def upload(
        self, local_path: Path, target: str, *, overwrite: bool = False
    ) -> None: ...

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None: ...

    async def delete(self, path: str) -> None: ...

    async def hash_file(self, path: str) -> str | None: ...

    async def playback_url(self, path: str) -> str | None: ...


def build_endpoint_path(endpoint_root: str, library_root: str, logical_path: str) -> str:
    """Compose the adapter-facing path from endpoint, library and logical roots."""
    return join_logical_path(endpoint_root, library_root, logical_path)


async def close_adapter(adapter: MediaEndpoint) -> None:
    close = getattr(adapter, "aclose", None)
    if close is not None:
        await close()
