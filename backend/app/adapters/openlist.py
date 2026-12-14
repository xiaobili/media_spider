"""OpenList endpoint adapter.

Implements the MediaEndpoint protocol against OpenList's REST API, including
business-code checks, paginated listings, upload encoding probes, and the
get+list consistency window observed for QUARK (M0 reports).
"""

import asyncio
import contextlib
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx

from app.adapters.base import (
    MAX_ENDPOINT_CONCURRENCY,
    DirPage,
    EndpointCapabilities,
)
from app.core.errors import AppError, EndpointError, ErrorCode
from app.core.paths import (
    ensure_path_within_root,
    join_logical_path,
    normalize_logical_path,
)
from app.domain.values import FileInfo

RETRY_ATTEMPTS = 3
JSON_TIMEOUT = 60.0
UPLOAD_TIMEOUT = 300.0
DEFAULT_CONSISTENCY_TIMEOUT = 45.0
DEFAULT_POLL_INTERVAL = 1.0
POLL_START_INTERVAL = 0.1
UPLOAD_MODES = ("all", "slashes", "raw")


def _modified_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if not isinstance(value, str) or not value:
        return None
    text = value.replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return int(moment.timestamp() * 1000)


def _not_found(message: str) -> bool:
    lowered = message.casefold()
    return any(token in lowered for token in ("object not found", "not found", "不存在"))


def _conflict(message: str) -> bool:
    lowered = message.casefold()
    return any(
        token in lowered
        for token in ("file exists", "exist", "重名", "同名", "23008", "file is doloading")
    )


def _transient(message: str) -> bool:
    lowered = message.casefold()
    return any(
        token in lowered
        for token in ("object not found", "upload proof fail", "网盘请求异常", "23008")
    )


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


class OpenListEndpoint:
    def __init__(
        self,
        endpoint_id: str,
        base_url: str,
        root_path: str = "/",
        *,
        token: str | None = None,
        username: str | None = None,
        password: str | None = None,
        client: httpx.AsyncClient | None = None,
        verify_writes: bool = True,
        consistency_timeout: float = DEFAULT_CONSISTENCY_TIMEOUT,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        concurrency_limit: int = MAX_ENDPOINT_CONCURRENCY,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.endpoint_id = endpoint_id
        self.base_url = base_url.rstrip("/")
        self.root_path = normalize_logical_path(root_path)
        self._token = token
        self.username = username
        self.password = password
        self._owns_client = client is None
        self.client = client or httpx.AsyncClient(
            timeout=httpx.Timeout(JSON_TIMEOUT, read=UPLOAD_TIMEOUT, write=UPLOAD_TIMEOUT)
        )
        self.verify_writes = verify_writes
        self.consistency_timeout = consistency_timeout
        self.poll_interval = poll_interval
        self.concurrency_limit = concurrency_limit
        self._sleep = sleep
        self._semaphore = asyncio.Semaphore(max(1, concurrency_limit))
        self._login_lock = asyncio.Lock()
        self._upload_mode: str | None = None
        self._list_inflight: dict[str, asyncio.Task[set[str] | None]] = {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self.client.aclose()

    # ------------------------------------------------------------------ paths

    def _path(self, path: str) -> str:
        normalized = normalize_logical_path(path)
        return ensure_path_within_root(normalized, self.root_path)

    def _url(self, path: str) -> str:
        return self.base_url + path

    def _headers(self) -> dict[str, str]:
        return {"Authorization": self._token} if self._token else {}

    # ------------------------------------------------------------------- auth

    async def _ensure_token(self) -> None:
        if self._token:
            return
        if not self.username or not self.password:
            raise EndpointError(
                "OpenList 凭据未配置",
                code=ErrorCode.ENDPOINT_AUTH_FAILED,
            )
        async with self._login_lock:
            if self._token:
                return
            try:
                response = await self.client.post(
                    self._url("/api/auth/login"),
                    json={"username": self.username, "password": self.password},
                )
            except httpx.HTTPError as exc:
                raise EndpointError("OpenList 登录失败") from exc
            if response.status_code in (401, 403):
                raise EndpointError(
                    "OpenList 用户名或密码错误",
                    code=ErrorCode.ENDPOINT_AUTH_FAILED,
                )
            payload = response.json()
            data = payload.get("data") or {}
            token = data.get("token")
            if payload.get("code") != 200 or not token:
                raise EndpointError(
                    "OpenList 登录失败",
                    code=ErrorCode.ENDPOINT_AUTH_FAILED,
                )
            self._token = str(token)

    # ---------------------------------------------------------------- requests

    async def _request_json(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        relogged = False
        last_error: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            await self._ensure_token()
            try:
                async with self._semaphore:
                    response = await self.client.request(
                        method,
                        self._url(path),
                        json=body,
                        headers=self._headers(),
                    )
            except httpx.HTTPError as exc:
                last_error = exc
                await self._sleep(0.5 * (2**attempt))
                continue
            if response.status_code == 401 and not relogged and self.username:
                relogged = True
                self._token = None
                continue
            if response.status_code == 429:
                with contextlib.suppress(ValueError):
                    await self._sleep(float(response.headers.get("Retry-After", "1")))
                continue
            if response.status_code >= 500:
                await self._sleep(0.5 * (2**attempt))
                continue
            if response.status_code in (401, 403):
                raise EndpointError(
                    "OpenList 认证失败",
                    code=ErrorCode.ENDPOINT_AUTH_FAILED,
                )
            if response.status_code >= 400:
                raise EndpointError(
                    f"OpenList 返回 HTTP {response.status_code}",
                    detail={"path": path},
                )
            payload = response.json()
            if not isinstance(payload, dict):
                raise EndpointError("OpenList 响应格式异常", detail={"path": path})
            return payload
        if last_error is not None:
            raise EndpointError("OpenList 网络不可达", detail={"path": path}) from last_error
        raise EndpointError("OpenList 暂不可用", detail={"path": path})

    async def _send_raw(
        self, method: str, path: str, *, headers: dict[str, str], content: bytes
    ) -> httpx.Response:
        relogged = False
        last_error: Exception | None = None
        for attempt in range(RETRY_ATTEMPTS):
            await self._ensure_token()
            request_headers = dict(headers)
            request_headers.update(self._headers())
            try:
                async with self._semaphore:
                    response = await self.client.request(
                        method, self._url(path), content=content, headers=request_headers
                    )
            except httpx.HTTPError as exc:
                last_error = exc
                await self._sleep(0.5 * (2**attempt))
                continue
            if response.status_code == 401 and not relogged and self.username:
                relogged = True
                self._token = None
                continue
            if response.status_code == 429:
                with contextlib.suppress(ValueError):
                    await self._sleep(float(response.headers.get("Retry-After", "1")))
                continue
            if response.status_code >= 500:
                await self._sleep(0.5 * (2**attempt))
                continue
            if response.status_code in (401, 403):
                raise EndpointError(
                    "OpenList 认证失败", code=ErrorCode.ENDPOINT_AUTH_FAILED
                )
            if response.status_code >= 400:
                raise EndpointError(f"OpenList 返回 HTTP {response.status_code}")
            return response
        if last_error is not None:
            raise EndpointError("OpenList 网络不可达") from last_error
        raise EndpointError("OpenList 暂不可用")

    def _business_error(self, payload: dict[str, Any], path: str) -> EndpointError:
        message = str(payload.get("message") or "")
        return EndpointError(
            f"OpenList 操作失败: {payload.get('code')} {message}".strip(),
            detail={"path": path, "code": payload.get("code")},
        )

    # ------------------------------------------------------------ capabilities

    async def capabilities(self, refresh: bool = False) -> EndpointCapabilities:
        payload = await self._request_json(
            "POST",
            "/api/fs/list",
            {
                "path": self.root_path,
                "password": "",
                "page": 1,
                "per_page": 1,
                "refresh": False,
            },
        )
        if payload.get("code") != 200:
            raise self._business_error(payload, self.root_path)
        return EndpointCapabilities(
            list=True,
            stat=True,
            mkdir=True,
            rename=True,
            move=True,
            upload=True,
            write_text=True,
            delete=True,
            hash=False,
            playback_url=True,
            driver="openlist",
            concurrency_limit=self.concurrency_limit,
        )

    # ------------------------------------------------------------------- read

    async def list_dir(
        self,
        path: str,
        page: int = 1,
        page_size: int = 200,
        *,
        refresh: bool = False,
    ) -> DirPage:
        if page < 1:
            raise ValueError("page must be >= 1")
        if not 1 <= page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")
        normalized = self._path(path)
        payload = await self._request_json(
            "POST",
            "/api/fs/list",
            {
                "path": normalized,
                "password": "",
                "page": page,
                "per_page": page_size,
                "refresh": refresh,
            },
        )
        if payload.get("code") != 200:
            raise self._business_error(payload, normalized)
        data = payload.get("data") or {}
        content = data.get("content") or []
        entries: list[FileInfo] = []
        for item in content:
            name = item.get("name")
            if not isinstance(name, str) or not name:
                continue
            is_dir = bool(item.get("is_dir"))
            entries.append(
                FileInfo(
                    path=join_logical_path(normalized, name),
                    size=0 if is_dir else int(item.get("size") or 0),
                    mtime_ms=_modified_ms(item.get("modified")),
                    is_dir=is_dir,
                )
            )
        return DirPage(
            path=normalized,
            entries=tuple(entries),
            page=page,
            page_size=page_size,
            total=int(data.get("total") or len(entries)),
        )

    async def _get_data(self, path: str) -> dict[str, Any] | None:
        normalized = self._path(path)
        payload = await self._request_json(
            "POST", "/api/fs/get", {"path": normalized, "password": ""}
        )
        if payload.get("code") == 200:
            data = payload.get("data")
            return data if isinstance(data, dict) else None
        message = str(payload.get("message") or "")
        if _not_found(message):
            return None
        raise self._business_error(payload, normalized)

    async def stat(self, path: str) -> FileInfo | None:
        normalized = self._path(path)
        data = await self._get_data(normalized)
        if data is None:
            return None
        is_dir = bool(data.get("is_dir"))
        return FileInfo(
            path=normalized,
            size=0 if is_dir else int(data.get("size") or 0),
            mtime_ms=_modified_ms(data.get("modified")),
            is_dir=is_dir,
        )

    async def read_bytes(self, path: str, limit: int) -> bytes:
        if limit <= 0:
            raise ValueError("limit must be positive")
        normalized = self._path(path)
        data = await self._get_data(normalized)
        if data is None:
            raise FileNotFoundError(normalized)
        raw_url = data.get("raw_url")
        if not isinstance(raw_url, str) or not raw_url:
            raise EndpointError("OpenList 未返回下载地址", detail={"path": normalized})
        url = raw_url if raw_url.startswith("http") else self.base_url + raw_url
        for with_auth in (True, False):
            auth_failed = False
            last_error: Exception | None = None
            for attempt in range(RETRY_ATTEMPTS):
                try:
                    async with self._semaphore, self.client.stream(
                        "GET", url, headers=self._headers() if with_auth else {}
                    ) as response:
                        if response.status_code in (401, 403):
                            if with_auth:
                                auth_failed = True
                                break
                            raise EndpointError(
                                "OpenList 下载认证失败",
                                code=ErrorCode.ENDPOINT_AUTH_FAILED,
                            )
                        if response.status_code == 429:
                            last_error = EndpointError("OpenList 下载失败 HTTP 429")
                            with contextlib.suppress(ValueError):
                                await self._sleep(
                                    float(response.headers.get("Retry-After", "1"))
                                )
                            continue
                        if response.status_code >= 500:
                            # Providers report download rate limits as 500
                            # (e.g. Quark's ``限流``); back off and retry.
                            last_error = EndpointError(
                                f"OpenList 下载失败 HTTP {response.status_code}"
                            )
                            await self._sleep(0.5 * (2**attempt))
                            continue
                        if response.status_code >= 400:
                            raise EndpointError(
                                f"OpenList 下载失败 HTTP {response.status_code}"
                            )
                        collected = bytearray()
                        async for chunk in response.aiter_bytes():
                            collected.extend(chunk[: max(0, limit - len(collected))])
                            if len(collected) >= limit:
                                break
                        return bytes(collected)
                except httpx.HTTPError as exc:
                    last_error = exc
                    await self._sleep(0.5 * (2**attempt))
                    continue
            if auth_failed:
                continue
            if isinstance(last_error, EndpointError):
                raise last_error
            if last_error is not None:
                raise EndpointError("OpenList 下载失败") from last_error
        raise EndpointError(
            "OpenList 下载认证失败", code=ErrorCode.ENDPOINT_AUTH_FAILED
        )

    async def playback_url(self, path: str) -> str | None:
        """Resolve the current download URL for a file, or None if unavailable."""
        normalized = self._path(path)
        data = await self._get_data(normalized)
        if data is None:
            return None
        raw_url = data.get("raw_url")
        if not isinstance(raw_url, str) or not raw_url:
            return None
        return raw_url if raw_url.startswith("http") else self.base_url + raw_url

    async def direct_playback_url(self, path: str) -> str | None:
        """Resolve a direct ``/d/`` download URL for STRM playback.

        OpenList may return a web-proxy ``/p/...`` URL in ``raw_url``. A
        ``direct`` STRM should point at the signed download endpoint instead,
        so swap the prefix and attach the response ``sign`` when missing.
        Absolute provider URLs are left untouched.
        """
        normalized = self._path(path)
        data = await self._get_data(normalized)
        if data is None:
            return None
        raw_url = data.get("raw_url")
        if not isinstance(raw_url, str) or not raw_url:
            return None
        return self._prefer_download_url(raw_url, data.get("sign"))

    def _prefer_download_url(self, raw_url: str, sign: Any) -> str:
        base = self.base_url.rstrip("/")
        if raw_url.startswith(("http://", "https://")):
            parts = urlsplit(raw_url)
            if not parts.path.startswith("/p/"):
                return raw_url
            if parts.netloc != urlsplit(base).netloc:
                return raw_url
            direct = urlunsplit(
                (
                    parts.scheme,
                    parts.netloc,
                    "/d/" + parts.path[len("/p/") :],
                    parts.query,
                    parts.fragment,
                )
            )
            return self._append_sign(direct, sign)

        if raw_url.startswith("/p/"):
            direct = "/d/" + raw_url[len("/p/") :]
        elif raw_url.startswith("/d/"):
            direct = raw_url
        else:
            return base + raw_url
        return base + self._append_sign(direct, sign)

    @staticmethod
    def _append_sign(url: str, sign: Any) -> str:
        if not isinstance(sign, str) or not sign:
            return url
        parts = urlsplit(url)
        query = parse_qsl(parts.query, keep_blank_values=True)
        if any(key == "sign" for key, _ in query):
            return url
        query.append(("sign", sign))
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
        )

    # ------------------------------------------------------------------ write

    async def mkdir(self, path: str) -> None:
        normalized = self._path(path)
        payload = await self._request_json(
            "POST", "/api/fs/mkdir", {"path": normalized}
        )
        if payload.get("code") != 200:
            message = str(payload.get("message") or "")
            if not _conflict(message):
                raise self._business_error(payload, normalized)
        if self.verify_writes:
            await self._wait_dir_visible(normalized)

    async def _remove(self, path: str) -> None:
        normalized = self._path(path)
        if normalized == "/":
            raise EndpointError("拒绝删除根目录")
        parent = _dirname(normalized)
        name = _basename(normalized)
        payload = await self._request_json(
            "POST", "/api/fs/remove", {"dir": parent, "names": [name]}
        )
        if payload.get("code") != 200 and not _not_found(
            str(payload.get("message") or "")
        ):
            raise self._business_error(payload, normalized)

    async def rmdir(self, path: str) -> None:
        await self._remove(path)
        if self.verify_writes:
            await self._wait_gone(self._path(path))

    async def rename(self, source: str, target: str) -> None:
        source_path = self._path(source)
        target_path = self._path(target)
        payload = await self._request_json(
            "POST",
            "/api/fs/rename",
            {
                "path": source_path,
                "name": _basename(target_path),
                "overwrite": False,
            },
        )
        if payload.get("code") != 200:
            message = str(payload.get("message") or "")
            if _conflict(message):
                raise AppError(
                    code=ErrorCode.PATH_CONFLICT,
                    message="OpenList 目标路径已存在",
                )
            raise self._business_error(payload, source_path)
        if self.verify_writes:
            await self._wait_visible(target_path)
            await self._wait_gone(source_path)

    async def move(self, source: str, target: str) -> None:
        source_path = self._path(source)
        target_path = self._path(target)
        source_dir = _dirname(source_path)
        target_dir = _dirname(target_path)
        if source_dir == target_dir:
            await self.rename(source_path, target_path)
            return
        source_name = _basename(source_path)
        target_name = _basename(target_path)
        if self.verify_writes:
            await self._wait_dir_visible(target_dir)

        payload = await self._request_json(
            "POST",
            "/api/fs/move",
            {
                "src_dir": source_dir,
                "dst_dir": target_dir,
                "names": [source_name],
                "overwrite": False,
                "skip_existing": False,
                "merge": False,
            },
        )
        if payload.get("code") != 200:
            message = str(payload.get("message") or "")
            if _conflict(message):
                raise AppError(
                    code=ErrorCode.PATH_CONFLICT,
                    message="OpenList 目标路径已存在",
                )
            raise self._business_error(payload, source_path)

        moved_path = join_logical_path(target_dir, source_name)
        if target_name != source_name:
            if self.verify_writes:
                # OpenList lists a just-moved object as temp until the
                # destination listing refreshes; renaming immediately can
                # fail with "failed to get src object: object not found"
                # although the move itself succeeded (Quark consistency
                # window). Wait until the moved file is listable.
                await self._wait_visible(moved_path)
            rename_payload = await self._request_json(
                "POST",
                "/api/fs/rename",
                {
                    "path": moved_path,
                    "name": target_name,
                    "overwrite": False,
                },
            )
            if rename_payload.get("code") != 200:
                raise self._business_error(rename_payload, moved_path)
        if self.verify_writes:
            await self._wait_visible(target_path)
            await self._wait_gone(source_path)

    def _encoded(self, path: str, mode: str) -> str:
        if mode == "all":
            return quote(path, safe="")
        if mode == "slashes":
            return quote(path, safe="/")
        if mode == "raw":
            return path
        raise ValueError(mode)

    async def _put_path(self, target: str, data: bytes, *, overwrite: bool) -> None:
        target_path = self._path(target)
        if overwrite:
            await self._remove(target_path)
        modes = list(UPLOAD_MODES)
        if not target_path.isascii() and "raw" in modes:
            modes.remove("raw")
        if self._upload_mode:
            modes = [self._upload_mode] + [mode for mode in modes if mode != self._upload_mode]

        last_message = "no upload mode attempted"
        for mode in modes:
            header_path = self._encoded(target_path, mode)
            for attempt in range(RETRY_ATTEMPTS):
                response = await self._send_raw(
                    "PUT",
                    "/api/fs/put",
                    headers={
                        "File-Path": header_path,
                        "Overwrite": "true" if overwrite else "false",
                        "Content-Type": "application/octet-stream",
                    },
                    content=data,
                )
                payload = response.json()
                code = payload.get("code")
                last_message = str(payload.get("message") or "")
                if code == 200:
                    self._upload_mode = mode
                    if self.verify_writes:
                        await self._wait_visible(target_path, size=len(data))
                    return
                if code == 403 or _conflict(last_message):
                    raise AppError(
                        code=ErrorCode.PATH_CONFLICT,
                        message="OpenList 目标路径已存在",
                    )
                if code == 500 and _transient(last_message):
                    await self._sleep(1.5 * (attempt + 1))
                    continue
                break
        raise EndpointError(
            f"OpenList 上传失败: {last_message}",
            detail={"path": target_path, "modes": modes},
        )

    async def upload(
        self, local_path: Path, target: str, *, overwrite: bool = False
    ) -> None:
        data = await asyncio.to_thread(local_path.read_bytes)
        await self._put_path(target, data, overwrite=overwrite)

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        await self._put_path(target, content.encode("utf-8"), overwrite=overwrite)

    async def delete(self, path: str) -> None:
        await self._remove(path)
        if self.verify_writes:
            await self._wait_gone(self._path(path))

    async def hash_file(self, path: str) -> str | None:
        return None

    # ----------------------------------------------------------- consistency

    async def _list_names(self, path: str) -> set[str] | None:
        """List a directory, coalescing concurrent refreshes of the same path.

        ``_wait_visible`` polls get+list for every in-flight write. Without
        coalescing, N concurrent writes into one directory trigger N full
        refresh listings per poll round, multiplying provider load until it
        throttles. Callers arriving while a refresh is in flight share it;
        once it finishes the next poll starts a fresh request.
        """
        normalized = self._path(path)
        task = self._list_inflight.get(normalized)
        if task is None or task.done():
            task = asyncio.create_task(self._fetch_list_names(normalized))
            self._list_inflight[normalized] = task
            task.add_done_callback(
                partial(self._clear_list_inflight, normalized)
            )
        return await asyncio.shield(task)

    def _clear_list_inflight(
        self, path: str, task: asyncio.Task[set[str] | None]
    ) -> None:
        if self._list_inflight.get(path) is task:
            del self._list_inflight[path]
        if not task.cancelled():
            task.exception()

    async def _fetch_list_names(self, normalized: str) -> set[str] | None:
        names: set[str] = set()
        page = 1
        per_page = 500
        while True:
            payload = await self._request_json(
                "POST",
                "/api/fs/list",
                {
                    "path": normalized,
                    "password": "",
                    "page": page,
                    "per_page": per_page,
                    "refresh": True,
                },
            )
            if payload.get("code") != 200:
                return None
            data = payload.get("data") or {}
            content = data.get("content") or []
            names.update(
                item["name"] for item in content if isinstance(item.get("name"), str)
            )
            total = int(data.get("total") or len(names))
            if not content or len(names) >= total:
                return names
            page += 1

    def _poll_delay(self, round_index: int) -> float:
        """Back off from a short first probe to ``poll_interval``.

        Eventual consistency is usually a few hundred milliseconds; sleeping
        a full second before the first retry adds that second to every write.
        """
        return min(self.poll_interval, POLL_START_INTERVAL * (2**round_index))

    async def _wait_visible(self, path: str, *, size: int | None = None) -> None:
        normalized = self._path(path)
        parent = _dirname(normalized)
        name = _basename(normalized)
        deadline = time.monotonic() + self.consistency_timeout
        round_index = 0
        while time.monotonic() < deadline:
            info, names = await asyncio.gather(
                self.stat(normalized), self._list_names(parent)
            )
            if (
                info is not None
                and (size is None or info.size == size)
                and names is not None
                and name in names
            ):
                return
            await self._sleep(self._poll_delay(round_index))
            round_index += 1
        raise AppError(
            code=ErrorCode.CONSISTENCY_TIMEOUT,
            message="OpenList get/list 一致性验证超时",
            detail={"path": normalized},
        )

    async def _wait_gone(self, path: str) -> None:
        normalized = self._path(path)
        deadline = time.monotonic() + self.consistency_timeout
        round_index = 0
        while time.monotonic() < deadline:
            if await self.stat(normalized) is None:
                return
            await self._sleep(self._poll_delay(round_index))
            round_index += 1
        raise AppError(
            code=ErrorCode.CONSISTENCY_TIMEOUT,
            message="OpenList 路径删除后仍可见",
            detail={"path": normalized},
        )

    async def _wait_dir_visible(self, path: str) -> None:
        normalized = self._path(path)
        if normalized == "/":
            return
        parent = _dirname(normalized)
        name = _basename(normalized)
        deadline = time.monotonic() + self.consistency_timeout
        round_index = 0
        while time.monotonic() < deadline:
            names = await self._list_names(parent)
            if names is not None and name in names:
                return
            await self._sleep(self._poll_delay(round_index))
            round_index += 1
        raise AppError(
            code=ErrorCode.CONSISTENCY_TIMEOUT,
            message="OpenList 目标目录不可见",
            detail={"path": normalized},
        )
