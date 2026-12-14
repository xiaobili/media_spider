import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from app.adapters.openlist import OpenListEndpoint
from app.core.errors import AppError, EndpointError, ErrorCode
from app.core.paths import InvalidPathError


async def noop_sleep(_: float) -> None:
    return None


def make_adapter(
    client: httpx.AsyncClient,
    *,
    root_path: str = "/",
    verify_writes: bool = False,
    **kwargs: Any,
) -> OpenListEndpoint:
    return OpenListEndpoint(
        "ep_1",
        "http://openlist",
        root_path,
        token="token",
        client=client,
        verify_writes=verify_writes,
        poll_interval=0.0,
        sleep=noop_sleep,
        **kwargs,
    )


def request_json(request: httpx.Request) -> Any:
    return json.loads(request.content)


def response(
    code: int = 200,
    data: Any = None,
    message: str = "",
    status: int = 200,
) -> httpx.Response:
    return httpx.Response(
        status, json={"code": code, "message": message, "data": data}
    )


@respx.mock
async def test_capabilities_probes_list() -> None:
    route = respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": [], "total": 0})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        capabilities = await adapter.capabilities()
    finally:
        await client.aclose()

    assert capabilities.driver == "openlist"
    assert capabilities.list and capabilities.mkdir and capabilities.delete
    assert capabilities.hash is False
    assert capabilities.playback_url is True
    request = route.calls[0].request
    assert request.headers["authorization"] == "token"
    assert request_json(request)["path"] == "/"


@respx.mock
async def test_list_dir_paginates_and_parses_entries() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = request_json(request)["page"]
        if page == 1:
            return response(
                data={
                    "content": [
                        {
                            "name": "Show",
                            "is_dir": True,
                            "size": 0,
                            "modified": "2023-11-14T22:13:20Z",
                        },
                        {"name": "a.mkv", "is_dir": False, "size": 123},
                    ],
                    "total": 3,
                }
            )
        return response(
            data={"content": [{"name": "b.srt", "is_dir": False, "size": 9}], "total": 3}
        )

    route = respx.post("http://openlist/api/fs/list").mock(side_effect=handler)
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        first = await adapter.list_dir("/", page=1, page_size=2)
        second = await adapter.list_dir("/", page=2, page_size=2)
    finally:
        await client.aclose()

    assert [entry.path for entry in first.entries] == ["/Show", "/a.mkv"]
    assert first.entries[0].is_dir is True
    assert first.entries[0].mtime_ms == 1_700_000_000_000
    assert first.entries[1].size == 123
    assert [entry.path for entry in second.entries] == ["/b.srt"]
    assert first.total == 3
    assert len(route.calls) == 2


@respx.mock
async def test_list_dir_forwards_refresh_flag() -> None:
    """Listing must be able to bypass OpenList's directory cache.

    Files saved to the drive by other clients stay invisible to ``fs/list``
    until a request asks OpenList to refresh its cache; scans need that.
    """
    route = respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": [], "total": 0})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.list_dir("/Show")
        await adapter.list_dir("/Show", refresh=True)
    finally:
        await client.aclose()

    bodies = [request_json(call.request) for call in route.calls]
    assert bodies[0]["refresh"] is False
    assert bodies[1]["refresh"] is True


@respx.mock
async def test_stat_returns_none_for_missing() -> None:
    responses = [
        response(data={"name": "a.mkv", "is_dir": False, "size": 12}),
        response(code=500, message="failed to get src object: object not found"),
    ]
    respx.post("http://openlist/api/fs/get").mock(side_effect=responses)
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        found = await adapter.stat("/a.mkv")
        missing = await adapter.stat("/missing.mkv")
    finally:
        await client.aclose()

    assert found is not None and found.size == 12
    assert missing is None


@respx.mock
async def test_read_bytes_uses_raw_url_with_limit() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(data={"name": "a.txt", "raw_url": "/d/a.txt"})
    )
    raw = respx.get("http://openlist/d/a.txt").mock(
        return_value=httpx.Response(200, content=b"abcdef")
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        data = await adapter.read_bytes("/a.txt", limit=3)
    finally:
        await client.aclose()

    assert data == b"abc"
    assert raw.calls[0].request.headers["authorization"] == "token"


@respx.mock
async def test_read_bytes_retries_transient_5xx() -> None:
    """Providers surface download rate limits as HTTP 500; retry them."""
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(data={"name": "a.txt", "raw_url": "/d/a.txt"})
    )
    raw = respx.get("http://openlist/d/a.txt").mock(
        side_effect=[
            httpx.Response(500, text="failed get link: 限流"),
            httpx.Response(200, content=b"abcdef"),
        ]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        data = await adapter.read_bytes("/a.txt", limit=3)
    finally:
        await client.aclose()

    assert data == b"abc"
    assert len(raw.calls) == 2


@respx.mock
async def test_mkdir_treats_exists_as_success() -> None:
    route = respx.post("http://openlist/api/fs/mkdir").mock(
        side_effect=[response(), response(code=500, message="file exists")]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.mkdir("/Show")
        await adapter.mkdir("/Show")
    finally:
        await client.aclose()

    assert len(route.calls) == 2


@respx.mock
async def test_rename_and_conflict() -> None:
    route = respx.post("http://openlist/api/fs/rename").mock(
        side_effect=[
            response(),
            response(code=500, message="当前目录有重名文件"),
        ]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.rename("/Show/old.mkv", "/Show/new.mkv")
        with pytest.raises(AppError) as error:
            await adapter.rename("/Show/a.mkv", "/Show/b.mkv")
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.PATH_CONFLICT
    body = request_json(route.calls[0].request)
    assert body == {"path": "/Show/old.mkv", "name": "new.mkv", "overwrite": False}


@respx.mock
async def test_move_with_rename_uses_move_then_rename() -> None:
    move_route = respx.post("http://openlist/api/fs/move").mock(return_value=response())
    rename_route = respx.post("http://openlist/api/fs/rename").mock(return_value=response())
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.move("/Show/e01.mkv", "/Show/Season 01/Show - S01E01.mkv")
    finally:
        await client.aclose()

    move_body = request_json(move_route.calls[0].request)
    assert move_body["src_dir"] == "/Show"
    assert move_body["dst_dir"] == "/Show/Season 01"
    assert move_body["names"] == ["e01.mkv"]
    rename_body = request_json(rename_route.calls[0].request)
    assert rename_body["path"] == "/Show/Season 01/e01.mkv"
    assert rename_body["name"] == "Show - S01E01.mkv"


@respx.mock
async def test_move_waits_for_moved_file_before_rename() -> None:
    """A rename straight after a move can hit OpenList's temp mask.

    OpenList caches a just-moved object as temp until its destination listing
    refreshes; a rename that resolves the source through that cache fails with
    ``failed to get src object: object not found`` even though the move
    succeeded. The adapter must wait for the moved file to be listable first.
    """
    state = {"lists": 0, "renamed": False}

    def list_handler(request: httpx.Request) -> httpx.Response:
        if request_json(request)["path"] == "/Show":
            return response(
                data={"content": [{"name": "Season 01", "is_dir": True}], "total": 1}
            )
        state["lists"] += 1
        names: list[str] = []
        if state["lists"] >= 2:
            names = ["e01.mkv"]
        if state["renamed"]:
            names = ["e01.mkv", "Show - S01E01.mkv"]
        content = [{"name": name} for name in names]
        return response(data={"content": content, "total": len(content)})

    def get_handler(request: httpx.Request) -> httpx.Response:
        path = request_json(request)["path"]
        if path == "/Show/Season 01/e01.mkv" and state["lists"] >= 2:
            return response(data={"name": "e01.mkv", "size": 5})
        if path == "/Show/Season 01/Show - S01E01.mkv" and state["renamed"]:
            return response(data={"name": "Show - S01E01.mkv", "size": 5})
        return response(code=500, message="failed to get src object: object not found")

    def rename_handler(_: httpx.Request) -> httpx.Response:
        if state["lists"] < 2:
            return response(
                code=500, message="failed to get src object: object not found"
            )
        state["renamed"] = True
        return response()

    respx.post("http://openlist/api/fs/list").mock(side_effect=list_handler)
    respx.post("http://openlist/api/fs/get").mock(side_effect=get_handler)
    respx.post("http://openlist/api/fs/move").mock(return_value=response())
    respx.post("http://openlist/api/fs/rename").mock(side_effect=rename_handler)

    client = httpx.AsyncClient()
    adapter = make_adapter(client, verify_writes=True, consistency_timeout=1.0)
    try:
        await adapter.move("/Show/e01.mkv", "/Show/Season 01/Show - S01E01.mkv")
    finally:
        await client.aclose()

    assert state["renamed"] is True


@respx.mock
async def test_upload_encoding_fallback_and_cache(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        header = request.headers["file-path"]
        calls.append(header)
        if "%2F" in header:
            return response(
                code=500,
                message="failed to get dir [/root]: object not found",
            )
        return response()

    route = respx.put("http://openlist/api/fs/put").mock(side_effect=handler)
    source = tmp_path / "poster.jpg"
    source.write_bytes(b"jpeg")
    client = httpx.AsyncClient()
    adapter = make_adapter(client, root_path="/root")
    try:
        await adapter.upload(source, "/root/poster.jpg")
        await adapter.upload(source, "/root/poster.jpg")
    finally:
        await client.aclose()

    assert calls[:3] == ["%2Froot%2Fposter.jpg"] * 3
    assert calls[3] == "/root/poster.jpg"
    assert calls[4] == "/root/poster.jpg"
    assert len(route.calls) == 5


@respx.mock
async def test_upload_verifies_get_and_list(tmp_path: Path) -> None:
    source = tmp_path / "poster.jpg"
    source.write_bytes(b"jpeg")
    put_route = respx.put("http://openlist/api/fs/put").mock(return_value=response())
    get_route = respx.post("http://openlist/api/fs/get").mock(
        return_value=response(data={"name": "poster.jpg", "size": 4})
    )
    list_route = respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": [{"name": "poster.jpg"}]})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(
        client, verify_writes=True, consistency_timeout=1.0
    )
    try:
        await adapter.upload(source, "/poster.jpg")
    finally:
        await client.aclose()

    assert len(put_route.calls) == 1
    assert get_route.called
    assert list_route.called


@respx.mock
async def test_consistency_timeout_raises(tmp_path: Path) -> None:
    source = tmp_path / "poster.jpg"
    source.write_bytes(b"jpeg")
    respx.put("http://openlist/api/fs/put").mock(return_value=response())
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(code=500, message="object not found")
    )
    respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": []})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(
        client, verify_writes=True, consistency_timeout=0.05
    )
    try:
        with pytest.raises(AppError) as error:
            await adapter.upload(source, "/poster.jpg")
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.CONSISTENCY_TIMEOUT


@respx.mock
async def test_consistency_poll_backs_off(tmp_path: Path) -> None:
    """First probe is short, then the delay doubles up to poll_interval."""
    source = tmp_path / "a.bin"
    source.write_bytes(b"x")
    respx.put("http://openlist/api/fs/put").mock(return_value=response())
    respx.post("http://openlist/api/fs/get").mock(
        side_effect=[
            response(code=500, message="object not found"),
            response(code=500, message="object not found"),
            response(data={"name": "a.bin", "size": 1}),
        ]
    )
    respx.post("http://openlist/api/fs/list").mock(
        side_effect=[
            response(data={"content": []}),
            response(data={"content": []}),
            response(data={"content": [{"name": "a.bin"}], "total": 1}),
        ]
    )
    delays: list[float] = []

    async def record(delay: float) -> None:
        delays.append(delay)

    client = httpx.AsyncClient()
    adapter = OpenListEndpoint(
        "ep_1",
        "http://openlist",
        "/",
        token="token",
        client=client,
        verify_writes=True,
        poll_interval=1.0,
        consistency_timeout=5.0,
        sleep=record,
    )
    try:
        await adapter.upload(source, "/a.bin")
    finally:
        await client.aclose()

    assert delays == pytest.approx([0.1, 0.2])


@respx.mock
async def test_write_text_and_delete() -> None:
    put_route = respx.put("http://openlist/api/fs/put").mock(return_value=response())
    remove_route = respx.post("http://openlist/api/fs/remove").mock(
        return_value=response()
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.write_text("/a.nfo", "<movie/>")
        await adapter.delete("/a.nfo")
        await adapter.rmdir("/Season 01")
    finally:
        await client.aclose()

    put = put_route.calls[0].request
    assert put.content == b"<movie/>"
    assert put.headers["file-path"] == "%2Fa.nfo"
    bodies = [request_json(call.request) for call in remove_route.calls]
    assert bodies[0] == {"dir": "/", "names": ["a.nfo"]}
    assert bodies[1] == {"dir": "/", "names": ["Season 01"]}


@respx.mock
async def test_username_password_login() -> None:
    login_route = respx.post("http://openlist/api/auth/login").mock(
        return_value=response(data={"token": "fresh-token"})
    )
    list_route = respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": [], "total": 0})
    )
    client = httpx.AsyncClient()
    adapter = OpenListEndpoint(
        "ep_1",
        "http://openlist",
        "/",
        username="admin",
        password="pw",
        client=client,
        verify_writes=False,
    )
    try:
        await adapter.capabilities()
    finally:
        await client.aclose()

    assert request_json(login_route.calls[0].request) == {
        "username": "admin",
        "password": "pw",
    }
    assert list_route.calls[0].request.headers["authorization"] == "fresh-token"


@respx.mock
async def test_upload_overwrite_removes_first(tmp_path: Path) -> None:
    remove_route = respx.post("http://openlist/api/fs/remove").mock(
        return_value=response()
    )
    put_route = respx.put("http://openlist/api/fs/put").mock(return_value=response())
    source = tmp_path / "poster.jpg"
    source.write_bytes(b"jpeg")
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        await adapter.upload(source, "/poster.jpg", overwrite=True)
    finally:
        await client.aclose()

    assert remove_route.called
    assert put_route.calls[0].request.headers["overwrite"] == "true"


@respx.mock
async def test_root_containment() -> None:
    client = httpx.AsyncClient()
    adapter = make_adapter(client, root_path="/root")
    try:
        with pytest.raises(InvalidPathError):
            await adapter.list_dir("/other")
    finally:
        await client.aclose()


@respx.mock
async def test_http_auth_error_maps() -> None:
    respx.post("http://openlist/api/fs/list").mock(
        return_value=httpx.Response(401, json={"code": 401, "message": "unauthorized"})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        with pytest.raises(EndpointError) as error:
            await adapter.capabilities()
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.ENDPOINT_AUTH_FAILED


@respx.mock
async def test_rename_verifies_target_and_source() -> None:
    respx.post("http://openlist/api/fs/rename").mock(return_value=response())
    respx.post("http://openlist/api/fs/get").mock(
        side_effect=[
            response(data={"name": "new.mkv", "size": 10}),
            response(code=500, message="object not found"),
        ]
    )
    respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": [{"name": "new.mkv"}], "total": 1})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client, verify_writes=True, consistency_timeout=1.0)
    try:
        await adapter.rename("/Show/old.mkv", "/Show/new.mkv")
    finally:
        await client.aclose()


@respx.mock
async def test_move_waits_for_destination_directory() -> None:
    respx.post("http://openlist/api/fs/list").mock(
        side_effect=[
            response(data={"content": [{"name": "Season 01", "is_dir": True}]}),
            response(data={"content": [{"name": "e01.mkv"}], "total": 1}),
        ]
    )
    respx.post("http://openlist/api/fs/move").mock(return_value=response())
    respx.post("http://openlist/api/fs/get").mock(
        side_effect=[
            response(data={"name": "e01.mkv", "size": 5}),
            response(code=500, message="object not found"),
        ]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client, verify_writes=True, consistency_timeout=1.0)
    try:
        await adapter.move("/Show/e01.mkv", "/Show/Season 01/e01.mkv")
    finally:
        await client.aclose()


@respx.mock
async def test_http_500_is_retried() -> None:
    route = respx.post("http://openlist/api/fs/list").mock(
        side_effect=[
            httpx.Response(500, json={"code": 500, "message": "boom"}),
            response(data={"content": [], "total": 0}),
        ]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        capabilities = await adapter.capabilities()
    finally:
        await client.aclose()

    assert capabilities.driver == "openlist"
    assert len(route.calls) == 2


@respx.mock
async def test_login_failure_maps_to_auth_error() -> None:
    respx.post("http://openlist/api/auth/login").mock(
        return_value=httpx.Response(401, json={"code": 401, "message": "bad"})
    )
    client = httpx.AsyncClient()
    adapter = OpenListEndpoint(
        "ep_1",
        "http://openlist",
        "/",
        username="admin",
        password="wrong",
        client=client,
        verify_writes=False,
    )
    try:
        with pytest.raises(EndpointError) as error:
            await adapter.capabilities()
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.ENDPOINT_AUTH_FAILED


@respx.mock
async def test_read_bytes_retries_without_auth() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(data={"name": "a.txt", "raw_url": "/d/a.txt"})
    )
    route = respx.get("http://openlist/d/a.txt").mock(
        side_effect=[
            httpx.Response(403),
            httpx.Response(200, content=b"data"),
        ]
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        data = await adapter.read_bytes("/a.txt", limit=10)
    finally:
        await client.aclose()

    assert data == b"data"
    assert len(route.calls) == 2


@respx.mock
async def test_upload_all_modes_fail(tmp_path: Path) -> None:
    route = respx.put("http://openlist/api/fs/put").mock(
        return_value=response(code=500, message="bad request")
    )
    source = tmp_path / "a.bin"
    source.write_bytes(b"x")
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        with pytest.raises(EndpointError):
            await adapter.upload(source, "/a.bin")
    finally:
        await client.aclose()

    assert len(route.calls) == 3


@respx.mock
async def test_stat_business_error_raises() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(code=500, message="permission denied")
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        with pytest.raises(EndpointError):
            await adapter.stat("/a.mkv")
    finally:
        await client.aclose()


@respx.mock
async def test_move_destination_directory_timeout() -> None:
    respx.post("http://openlist/api/fs/list").mock(
        return_value=response(data={"content": []})
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client, verify_writes=True, consistency_timeout=0.05)
    try:
        with pytest.raises(AppError) as error:
            await adapter.move("/Show/e01.mkv", "/Show/Season 01/e01.mkv")
    finally:
        await client.aclose()

    assert error.value.code is ErrorCode.CONSISTENCY_TIMEOUT


@respx.mock
async def test_direct_playback_url_swaps_proxy_for_download_endpoint() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(
            data={"name": "a.mkv", "raw_url": "/p/a.mkv", "sign": "sig:0"}
        )
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        url = await adapter.direct_playback_url("/a.mkv")
    finally:
        await client.aclose()

    assert url == "http://openlist/d/a.mkv?sign=sig%3A0"


@respx.mock
async def test_direct_playback_url_keeps_provider_url() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(
            data={
                "name": "a.mkv",
                "raw_url": "https://provider.example/p/a.mkv?token=x",
                "sign": "sig:0",
            }
        )
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        url = await adapter.direct_playback_url("/a.mkv")
    finally:
        await client.aclose()

    assert url == "https://provider.example/p/a.mkv?token=x"


@respx.mock
async def test_direct_playback_url_preserves_existing_signature() -> None:
    respx.post("http://openlist/api/fs/get").mock(
        return_value=response(
            data={
                "name": "a.mkv",
                "raw_url": "/d/a.mkv?sign=already",
                "sign": "ignored",
            }
        )
    )
    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    try:
        url = await adapter.direct_playback_url("/a.mkv")
    finally:
        await client.aclose()

    assert url == "http://openlist/d/a.mkv?sign=already"


async def test_list_names_coalesces_concurrent_refreshes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    client = httpx.AsyncClient()
    adapter = make_adapter(client)
    calls = 0
    release = asyncio.Event()

    async def fake_fetch(normalized: str) -> set[str] | None:
        nonlocal calls
        calls += 1
        await release.wait()
        return {"a.mkv"}

    monkeypatch.setattr(adapter, "_fetch_list_names", fake_fetch)
    try:
        tasks = [asyncio.create_task(adapter._list_names("/dir")) for _ in range(5)]
        await asyncio.sleep(0.01)
        assert calls == 1
        release.set()
        results = await asyncio.gather(*tasks)
        assert results == [{"a.mkv"}] * 5
        assert calls == 1

        assert await adapter._list_names("/dir") == {"a.mkv"}
        assert calls == 2
    finally:
        await client.aclose()
