"""M4 Task 3: executor multi-endpoint writes and poster download.

Uses a second local endpoint as the mirror/strm target and respx to mock
poster image downloads. Ops are inserted directly with the payload shape the
planner emits (Task 2): ``payload.target = {endpoint_id, root_path}`` and,
for posters, ``payload.source_url`` instead of ``local_path``.
"""

import asyncio
from pathlib import Path

import httpx
import pytest
import respx
from app.adapters.local import LocalEndpoint
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
from app.db.session import Database
from app.services.changeset_service import get_operations
from app.services.endpoint_service import build_adapter as real_build_adapter

from tests.integration.execution_helpers import make_executor, seed, write

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'metadata.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def add_mirror_endpoint(
    database: Database, media: Path, *, name: str = "mirror", root_path: str = "/"
) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=name,
            kind="local",
            base_url=str(media),
            root_path=root_path,
        )
        db.add(endpoint)
        await db.commit()
        return endpoint.id


async def raw_changeset(
    database: Database, library_id: str, operations: list[dict]
) -> str:
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id, status="planned", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        for operation in operations:
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    item_id=operation.get("item_id"),
                    kind=operation["kind"],
                    role=operation.get("role"),
                    source_path=operation.get("source_path"),
                    target_path=operation["target_path"],
                    payload_json=operation.get("payload", {}),
                    status="pending",
                )
            )
        await db.commit()
        return changeset.id


def target_context(endpoint_id: str, root_path: str) -> dict:
    return {"endpoint_id": endpoint_id, "root_path": root_path}


async def test_write_text_to_mirror_endpoint(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    nfo = "<?xml version=\"1.0\"?><movie><title>泥面人</title></movie>"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target_context(mirror_id, "/Mirror/Movies"),
                    "content": nfo,
                    "reason": "生成 NFO",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "movie.nfo"
    assert written.exists()
    assert written.read_text(encoding="utf-8") == nfo
    assert not (media / "Movies" / "泥面人 (2026)" / "movie.nfo").exists()
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"
    assert operations[0].inverse_json["kind"] == "delete"
    assert operations[0].inverse_json["target"] == {
        **target_context(mirror_id, "/Mirror/Movies"),
        "path": "/泥面人 (2026)/movie.nfo",
    }


async def test_upload_poster_from_source_url(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    poster_url = "https://image.tmdb.org/t/p/original/poster.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target_context(mirror_id, "/Mirror/Movies"),
                    "source_url": poster_url,
                    "reason": "上传海报",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    with respx.mock:
        respx.get(poster_url).mock(
            return_value=httpx.Response(
                200, content=PNG_BYTES, headers={"Content-Type": "image/jpeg"}
            )
        )
        await executor.apply(changeset_id)

    written = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "poster.jpg"
    assert written.exists()
    assert written.read_bytes() == PNG_BYTES
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"
    assert operations[0].inverse_json["kind"] == "delete"
    assert operations[0].inverse_json["target"] == {
        **target_context(mirror_id, "/Mirror/Movies"),
        "path": "/泥面人 (2026)/poster.jpg",
    }


async def test_upload_poster_retries_transient_download_error(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    poster_url = "https://image.tmdb.org/t/p/original/poster-retry.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target_context(mirror_id, "/Mirror/Movies"),
                    "source_url": poster_url,
                    "reason": "上传海报",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    with respx.mock:
        route = respx.get(poster_url).mock(
            side_effect=[
                httpx.ConnectError("boom"),
                httpx.Response(
                    200, content=PNG_BYTES, headers={"Content-Type": "image/jpeg"}
                ),
            ]
        )
        await executor.apply(changeset_id)

    written = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "poster.jpg"
    assert written.read_bytes() == PNG_BYTES
    assert len(route.calls) == 2
    async with database.session_factory() as db:
        [operation] = await get_operations(db, changeset_id)
    assert operation.status == "applied"


async def test_upload_poster_downloads_same_url_once(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    poster_url = "https://image.tmdb.org/t/p/original/shared-poster.jpg"
    target = target_context(mirror_id, "/Mirror/Movies")
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/A/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target,
                    "source_url": poster_url,
                    "reason": "上传海报",
                },
            },
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/B/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target,
                    "source_url": poster_url,
                    "reason": "上传海报",
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    with respx.mock:
        route = respx.get(poster_url).mock(
            return_value=httpx.Response(
                200, content=PNG_BYTES, headers={"Content-Type": "image/jpeg"}
            )
        )
        await executor.apply(changeset_id)

    assert (mirror_media / "Mirror" / "Movies" / "A" / "poster.jpg").exists()
    assert (mirror_media / "Mirror" / "Movies" / "B" / "poster.jpg").exists()
    assert len(route.calls) == 1


async def test_failed_download_does_not_block_other_ops(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    target = target_context(mirror_id, "/Mirror/Movies")
    nfo = "<?xml version=\"1.0\"?><movie><title>泥面人</title></movie>"
    bad_url = "https://image.tmdb.org/t/p/original/missing.jpg"
    html_url = "https://image.tmdb.org/t/p/original/not-image"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target,
                    "source_url": bad_url,
                    "reason": "上传海报",
                },
            },
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/fanart.jpg",
                "payload": {
                    "source": source,
                    "target": target,
                    "source_url": html_url,
                    "reason": "上传海报",
                },
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target,
                    "content": nfo,
                    "reason": "生成 NFO",
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    with respx.mock:
        respx.get(bad_url).mock(return_value=httpx.Response(404))
        respx.get(html_url).mock(
            return_value=httpx.Response(
                200, content=b"<html></html>", headers={"Content-Type": "text/html"}
            )
        )
        await executor.apply(changeset_id)

    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
        changeset = await db.get(ChangeSet, changeset_id)
    by_target = {op.target_path: op for op in operations}
    assert by_target["/泥面人 (2026)/poster.jpg"].status == "failed"
    assert by_target["/泥面人 (2026)/fanart.jpg"].status == "failed"
    assert by_target["/泥面人 (2026)/movie.nfo"].status == "applied"
    assert changeset is not None and changeset.status == "partially_applied"
    assert (mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "movie.nfo").exists()
    assert not (
        mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "poster.jpg"
    ).exists()


async def test_download_over_size_limit_fails(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    big_url = "https://image.tmdb.org/t/p/original/big.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target_context(mirror_id, "/Mirror/Movies"),
                    "source_url": big_url,
                    "reason": "上传海报",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    oversized = b"\x89PNG" + b"\x00" * (20 * 1024 * 1024 + 1)
    with respx.mock:
        respx.get(big_url).mock(
            return_value=httpx.Response(
                200, content=oversized, headers={"Content-Type": "image/png"}
            )
        )
        await executor.apply(changeset_id)

    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "failed"
    assert operations[0].error
    assert not (
        mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "poster.jpg"
    ).exists()


async def test_undo_deletes_files_on_mirror_endpoint(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    target = target_context(mirror_id, "/Mirror/Movies")
    nfo = "<?xml version=\"1.0\"?><movie><title>泥面人</title></movie>"
    poster_url = "https://image.tmdb.org/t/p/original/poster.jpg"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target,
                    "content": nfo,
                    "reason": "生成 NFO",
                },
            },
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "source": source,
                    "target": target,
                    "source_url": poster_url,
                    "reason": "上传海报",
                },
            },
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    with respx.mock:
        respx.get(poster_url).mock(
            return_value=httpx.Response(
                200, content=PNG_BYTES, headers={"Content-Type": "image/jpeg"}
            )
        )
        await executor.apply(changeset_id)

    nfo_file = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "movie.nfo"
    poster_file = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "poster.jpg"
    assert nfo_file.exists() and poster_file.exists()

    await executor.undo(changeset_id)

    assert not nfo_file.exists()
    assert not poster_file.exists()
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        operations = await get_operations(db, changeset_id)
    assert changeset is not None and changeset.status == "undone"
    assert all(op.status == "pending" for op in operations)


async def test_undo_restores_backup_on_mirror_endpoint(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    existing_nfo = mirror_media / "Mirror" / "Movies" / "泥面人 (2026)" / "movie.nfo"
    write(existing_nfo, b"old nfo content")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        source = target_context(library.endpoint_id, library.root_path)  # type: ignore[union-attr]
    target = target_context(mirror_id, "/Mirror/Movies")
    nfo = "<?xml version=\"1.0\"?><movie><title>泥面人</title></movie>"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target,
                    "content": nfo,
                    "reason": "生成 NFO",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    assert existing_nfo.read_text(encoding="utf-8") == nfo
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"
    assert operations[0].inverse_json["kind"] == "restore_backup"

    await executor.undo(changeset_id)

    assert existing_nfo.read_bytes() == b"old nfo content"
    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
    assert changeset is not None and changeset.status == "undone"


async def test_write_text_without_target_uses_library_endpoint(
    database: Database, tmp_path: Path
) -> None:
    """Backward compat: ops without payload.target write to the library endpoint."""
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    nfo = "<?xml version=\"1.0\"?><movie><title>泥面人</title></movie>"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {"content": nfo, "reason": "生成 NFO"},
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = media / "Movies" / "泥面人 (2026)" / "movie.nfo"
    assert written.exists()
    assert written.read_text(encoding="utf-8") == nfo
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"
    assert operations[0].inverse_json["kind"] == "delete"
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        endpoint_id = library.endpoint_id
    assert operations[0].inverse_json["target"] == {
        "endpoint_id": endpoint_id,
        "root_path": "/Movies",
        "path": "/泥面人 (2026)/movie.nfo",
    }


async def test_upload_with_local_path_still_works(
    database: Database, tmp_path: Path
) -> None:
    """Backward compat: M2-style upload ops keep using payload.local_path."""
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    source_file = tmp_path / "downloads" / "poster.jpg"
    write(source_file, PNG_BYTES)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "upload",
                "role": "poster",
                "target_path": "/泥面人 (2026)/poster.jpg",
                "payload": {
                    "local_path": str(source_file),
                    "reason": "上传海报",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = media / "Movies" / "泥面人 (2026)" / "poster.jpg"
    assert written.exists()
    assert written.read_bytes() == PNG_BYTES
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"


async def test_direct_strm_resolves_playback_url_at_apply(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``direct`` STRM ops swap the planned placeholder for the live URL."""
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        source = target_context(library.endpoint_id, library.root_path)
        endpoint_id = library.endpoint_id

    resolved: list[tuple[str, str]] = []

    async def fake_resolve(
        _db: object,
        resolved_endpoint: str,
        path: str,
        *,
        prefer_direct: bool = False,
    ) -> str:
        assert prefer_direct is True
        resolved.append((resolved_endpoint, path))
        return "http://openlist.local/d/Movies/A.mkv?sign=xyz"

    monkeypatch.setattr(
        "app.pipeline.executor.playback_service.resolve_playback_url", fake_resolve
    )
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "strm",
                "target_path": "/泥面人 (2026)/泥面人 (2026).strm",
                "payload": {
                    "source": source,
                    "target": source,
                    "content": "/api/stream/ep_placeholder/old",
                    "url_strategy": "direct",
                    "playback_endpoint_id": endpoint_id,
                    "playback_path": "/Movies/泥面人 (2026)/泥面人 (2026).mkv",
                    "reason": "生成 STRM",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).strm"
    assert written.read_text(encoding="utf-8") == (
        "http://openlist.local/d/Movies/A.mkv?sign=xyz\n"
    )
    assert resolved == [
        (endpoint_id, "/Movies/泥面人 (2026)/泥面人 (2026).mkv")
    ]
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"


async def test_existing_strm_is_not_overwritten(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    existing = media / "Movies" / "A (2020)" / "A (2020).strm"
    write(existing, b"https://old.example/play\n")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        source = target_context(library.endpoint_id, library.root_path)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "strm",
                "target_path": "/A (2020)/A (2020).strm",
                "payload": {
                    "source": source,
                    "target": source,
                    "content": "https://new.example/play\n",
                    "url_strategy": "resolver",
                    "reason": "生成 STRM",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    assert existing.read_text(encoding="utf-8") == "https://old.example/play\n"
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"


async def test_existing_direct_strm_skips_url_resolution(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    existing = media / "Movies" / "A (2020)" / "A (2020).strm"
    write(existing, b"http://old.example/d/A.mkv\n")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        source = target_context(library.endpoint_id, library.root_path)
        endpoint_id = library.endpoint_id

    async def fake_resolve(*_args: object, **_kwargs: object) -> str:
        raise AssertionError("existing STRM must not resolve a playback URL")

    monkeypatch.setattr(
        "app.pipeline.executor.playback_service.resolve_playback_url", fake_resolve
    )
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "strm",
                "target_path": "/A (2020)/A (2020).strm",
                "payload": {
                    "source": source,
                    "target": source,
                    "content": "/api/stream/ep_placeholder/old",
                    "url_strategy": "direct",
                    "playback_endpoint_id": endpoint_id,
                    "playback_path": "/Movies/A (2020)/A (2020).mkv",
                    "reason": "生成 STRM",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    assert existing.read_text(encoding="utf-8") == "http://old.example/d/A.mkv\n"
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert operations[0].status == "applied"


class ParentAwareEndpoint(LocalEndpoint):
    """Local adapter that behaves like OpenList: mkdir is slow and non-recursive."""

    async def mkdir(self, path: str) -> None:
        await asyncio.sleep(0.05)
        await super().mkdir(path)

    async def write_text(
        self, target: str, content: str, *, overwrite: bool = False
    ) -> None:
        parent = self._fs_path(target).parent
        if not parent.is_dir():
            raise FileNotFoundError(f"parent directory missing: {parent}")
        await super().write_text(target, content, overwrite=overwrite)


async def test_foreign_mkdirs_run_before_dependent_writes(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        library.write_concurrency = 4
        source = target_context(library.endpoint_id, library.root_path)
        await db.commit()
    target = target_context(mirror_id, "/")
    content = "<movie />"
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "mkdir",
                "target_path": "/Mirror/A",
                "payload": {"target": target, "reason": "创建目录"},
            },
            {
                "kind": "mkdir",
                "target_path": "/Mirror/A/B",
                "payload": {"target": target, "reason": "创建目录"},
            },
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/Mirror/A/B/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target,
                    "content": content,
                    "reason": "生成 NFO",
                },
            },
        ],
    )
    monkeypatch.setattr(
        "app.pipeline.executor.build_adapter",
        lambda endpoint: (
            ParentAwareEndpoint(
                endpoint.id, endpoint.base_url or "", endpoint.root_path
            )
            if endpoint.id == mirror_id
            else real_build_adapter(endpoint)
        ),
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = mirror_media / "Mirror" / "A" / "B" / "movie.nfo"
    assert written.read_text(encoding="utf-8") == content
    async with database.session_factory() as db:
        operations = await get_operations(db, changeset_id)
    assert [op.status for op in operations] == ["applied", "applied", "applied"]


async def test_foreign_target_includes_endpoint_root(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror_media = tmp_path / "mirror"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    mirror_id = await add_mirror_endpoint(database, mirror_media, root_path="/cloud")
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        source = target_context(library.endpoint_id, library.root_path)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target_context(mirror_id, "/Mirror/Movies"),
                    "content": "<movie />",
                    "reason": "生成 NFO",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    written = (
        mirror_media / "cloud" / "Mirror" / "Movies" / "泥面人 (2026)" / "movie.nfo"
    )
    assert written.exists()


async def test_same_endpoint_target_root_is_honored(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "old.mkv")
    library_id = await seed(database, media)
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        assert library is not None
        source = target_context(library.endpoint_id, library.root_path)
    changeset_id = await raw_changeset(
        database,
        library_id,
        [
            {
                "kind": "write_text",
                "role": "movie_nfo",
                "target_path": "/泥面人 (2026)/movie.nfo",
                "payload": {
                    "source": source,
                    "target": target_context(str(source["endpoint_id"]), "/Mirror"),
                    "content": "<movie />",
                    "reason": "生成 NFO",
                },
            }
        ],
    )
    executor = await make_executor(database, library_id, tmp_path / "backups")

    await executor.apply(changeset_id)

    assert (media / "Mirror" / "泥面人 (2026)" / "movie.nfo").exists()
