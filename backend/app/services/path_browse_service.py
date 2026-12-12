"""Directory browsing used by the frontend path picker.

Two coordinate systems are supported:

* endpoint scope – paths are relative to the endpoint root, which is what
  library / STRM / mirror root paths expect;
* storage scope – paths are relative to the endpoint base (local mount point
  or OpenList root), which is what an endpoint's own root path expects.

Host browsing is separate: it lists absolute directories on the machine
running the server and is used to choose a local endpoint's mount point.
"""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import MediaEndpoint, close_adapter
from app.adapters.local import LocalEndpoint
from app.adapters.openlist import OpenListEndpoint
from app.core.errors import AppError, EndpointError, ErrorCode
from app.core.paths import (
    InvalidPathError,
    is_path_within_root,
    join_logical_path,
    path_inside,
)
from app.db.models import Endpoint
from app.services.endpoint_service import build_adapter

DEFAULT_PAGE_SIZE = 200


@dataclass(frozen=True, slots=True)
class PathEntry:
    name: str
    path: str


@dataclass(frozen=True, slots=True)
class PathPage:
    path: str
    parent: str | None
    entries: tuple[PathEntry, ...]
    page: int
    page_size: int
    total: int


def _relative_path(absolute: str, base: str) -> str:
    relative = path_inside(absolute, base)
    return f"/{relative}" if relative else "/"


def _parent_path(path: str) -> str | None:
    if path == "/":
        return None
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


async def _browse(
    adapter: MediaEndpoint,
    base: str,
    request_path: str,
    page: int,
    page_size: int,
) -> PathPage:
    try:
        target = join_logical_path(base, request_path)
        if not is_path_within_root(target, base):
            raise InvalidPathError(f"path {target} is outside root {base}")
    except InvalidPathError as exc:
        raise AppError(str(exc), code=ErrorCode.VALIDATION_ERROR) from exc

    try:
        listing = await adapter.list_dir(target, page, page_size)
    except OSError as exc:
        raise EndpointError(f"无法读取目录：{exc}") from exc

    current = _relative_path(target, base)
    entries = tuple(
        PathEntry(name=_basename(entry.path), path=_relative_path(entry.path, base))
        for entry in listing.entries
        if entry.is_dir
    )
    return PathPage(
        path=current,
        parent=_parent_path(current),
        entries=entries,
        page=listing.page,
        page_size=listing.page_size,
        total=listing.total,
    )


async def browse_endpoint(
    endpoint: Endpoint,
    *,
    scope: str,
    path: str,
    page: int,
    page_size: int,
) -> PathPage:
    base = endpoint.root_path if scope == "endpoint" else "/"
    adapter = build_adapter(endpoint, root_path="/")
    try:
        return await _browse(adapter, base, path, page, page_size)
    finally:
        await close_adapter(adapter)


def _credential(credentials: dict[str, str] | None, key: str) -> str | None:
    if not credentials:
        return None
    value = credentials.get(key)
    return value if isinstance(value, str) and value else None


def _draft_adapter(
    kind: str, base_url: str, credentials: dict[str, str] | None
) -> MediaEndpoint:
    base_url = base_url.strip()
    if not base_url:
        raise AppError("请先填写地址 / 根目录", code=ErrorCode.VALIDATION_ERROR)
    if kind == "local":
        return LocalEndpoint("draft", base_url, "/")
    if kind == "openlist":
        base_url = base_url.rstrip("/")
        if not base_url.startswith(("http://", "https://")):
            raise AppError(
                "OpenList 地址必须以 http:// 或 https:// 开头",
                code=ErrorCode.VALIDATION_ERROR,
            )
        return OpenListEndpoint(
            "draft",
            base_url,
            "/",
            token=_credential(credentials, "token"),
            username=_credential(credentials, "username"),
            password=_credential(credentials, "password"),
        )
    raise AppError(
        code=ErrorCode.ENDPOINT_UNSUPPORTED,
        message=f"不支持的端点类型: {kind}",
    )


async def browse_draft(
    *,
    kind: str,
    base_url: str,
    credentials: dict[str, str] | None,
    path: str,
    page: int,
    page_size: int,
) -> PathPage:
    adapter = _draft_adapter(kind, base_url, credentials)
    try:
        return await _browse(adapter, "/", path, page, page_size)
    finally:
        await close_adapter(adapter)


def _browse_host_sync(path: str, page: int, page_size: int) -> PathPage:
    if page < 1:
        raise AppError("page 必须大于等于 1", code=ErrorCode.VALIDATION_ERROR)
    if not 1 <= page_size <= 1000:
        raise AppError(
            "page_size 必须在 1 到 1000 之间", code=ErrorCode.VALIDATION_ERROR
        )

    candidate = Path(path)
    if not candidate.is_absolute():
        raise AppError("路径必须是绝对路径", code=ErrorCode.VALIDATION_ERROR)
    try:
        target = candidate.resolve()
    except (OSError, RuntimeError) as exc:
        raise AppError(f"无法解析路径：{exc}", code=ErrorCode.VALIDATION_ERROR) from exc

    names: list[str] = []
    try:
        with os.scandir(target) as iterator:
            for entry in iterator:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        names.append(entry.name)
                except OSError:
                    continue
    except OSError as exc:
        raise AppError(f"无法读取目录：{exc}", code=ErrorCode.VALIDATION_ERROR) from exc

    names.sort(key=str.casefold)
    total = len(names)
    start = (page - 1) * page_size
    entries = tuple(
        PathEntry(name=name, path=str(target / name))
        for name in names[start : start + page_size]
    )
    return PathPage(
        path=str(target),
        parent=None if target == Path("/") else str(target.parent),
        entries=entries,
        page=page,
        page_size=page_size,
        total=total,
    )


async def browse_host(path: str, page: int, page_size: int) -> PathPage:
    return await asyncio.to_thread(_browse_host_sync, path, page, page_size)


def _mkdir_host_sync(path: str) -> str:
    candidate = Path(path)
    if not candidate.is_absolute():
        raise AppError("路径必须是绝对路径", code=ErrorCode.VALIDATION_ERROR)
    try:
        target = candidate.resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        raise AppError(
            f"无法解析路径：{exc}", code=ErrorCode.VALIDATION_ERROR
        ) from exc
    if target.parent == target:
        return str(target)
    if not target.parent.is_dir():
        raise AppError(
            f"父目录不存在：{target.parent}", code=ErrorCode.VALIDATION_ERROR
        )
    try:
        target.mkdir(exist_ok=True)
    except FileExistsError as exc:
        raise AppError(
            f"同名文件已存在：{target}", code=ErrorCode.VALIDATION_ERROR
        ) from exc
    except OSError as exc:
        raise AppError(
            f"无法创建目录：{exc}", code=ErrorCode.VALIDATION_ERROR
        ) from exc
    return str(target)


async def mkdir_host(path: str) -> str:
    return await asyncio.to_thread(_mkdir_host_sync, path)
