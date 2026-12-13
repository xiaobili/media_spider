"""M4 acceptance: metadata, STRM playback and Emby refresh (Task 6).

Covers design §8.7 (STRM resolver), §8.8 (Emby refresh) and §7.3–7.5
(strm_options): a library with NFO/poster/STRM enabled plans and applies
operations to source, mirror and STRM endpoints; the STRM holds a signed
``/api/stream/{token}`` URL that resolves through the real OpenList adapter;
Emby refresh fires after apply and its failure never changes the apply result.
"""

import os
from pathlib import Path

import httpx
import pytest
import respx
from app.core.config import Settings
from app.core.crypto import SecretCipher
from app.core.secrets import set_secret_key
from app.db.models import ChangeSet, Endpoint, Library, MediaFile, MediaItem, Setting
from app.db.session import Database
from app.main import create_app
from app.services import changeset_service, emby_service
from app.services.playback_service import create_token, verify_token
from app.workers.apply_manager import ApplyManager
from fastapi.testclient import TestClient

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)
POSTER_URL = "https://img.local/poster.jpg"
EMBY_BASE = "http://emby.local:8096"
SECRET = "m4-acceptance-secret"


@pytest.fixture(autouse=True)
def _secret() -> None:
    set_secret_key(SECRET)
    yield
    set_secret_key(None)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'm4.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes = b"video") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


async def seed_library(
    database: Database,
    media: Path,
    *,
    metadata_target: str | None = None,
    mirror: Path | None = None,
    strm_dir: Path | None = None,
) -> tuple[str, str, str | None, str | None]:
    async with database.session_factory() as db:
        source = Endpoint(name="source", kind="local", base_url=str(media), root_path="/")
        db.add(source)
        await db.flush()
        mirror_id: str | None = None
        if mirror is not None:
            mirror_row = Endpoint(
                name="mirror", kind="local", base_url=str(mirror), root_path="/"
            )
            db.add(mirror_row)
            await db.flush()
            mirror_id = mirror_row.id
        strm_id: str | None = None
        if strm_dir is not None:
            strm_row = Endpoint(
                name="strm", kind="local", base_url=str(strm_dir), root_path="/"
            )
            db.add(strm_row)
            await db.flush()
            strm_id = strm_row.id

        options: dict = {}
        if metadata_target is not None:
            options["metadata_target"] = metadata_target
        if mirror_id is not None:
            options["mirror"] = {
                "endpoint_id": mirror_id,
                "root_path": "/Mirror/Movies",
            }
        if strm_id is not None:
            options["strm_targets"] = [
                {"endpoint_id": strm_id, "root_path": "/STRM/Movies"}
            ]
            options["url_strategy"] = "resolver"

        library = Library(
            name="Movies",
            endpoint_id=source.id,
            root_path="/Movies",
            media_type="movie",
            strm_options_json=options,
        )
        db.add(library)
        await db.commit()
        return library.id, source.id, mirror_id, strm_id


async def seed_movie(
    database: Database,
    library_id: str,
    *,
    title: str = "A",
    year: int = 2020,
    metadata: dict | None = None,
) -> None:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="movie",
            source_path="/A",
            parsed_title=title,
            year=year,
            status="matched",
            metadata_json=metadata or {"title": title, "year": year},
            confidence=95,
        )
        db.add(item)
        await db.flush()
        db.add(
            MediaFile(
                item_id=item.id,
                path="/A/old.mkv",
                role="video",
                size=5,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()


async def seed_emby(
    database: Database, *, library_id: str, item_id: str | None = "item_9"
) -> None:
    value = {
        "base_url": EMBY_BASE,
        "api_key_enc": SecretCipher(SECRET).encrypt("emby-key"),
        "library_mappings": [
            {
                "library_id": library_id,
                "emby_library": "Movies",
                "emby_item_id": item_id,
            }
        ],
    }
    async with database.session_factory() as db:
        db.add(Setting(key=emby_service.SETTING_KEY, value_json=value))
        await db.commit()


def manager_for(database: Database, tmp_path: Path) -> ApplyManager:
    return ApplyManager(
        database, Settings(data_dir=tmp_path / "run", secret_key=SECRET, log_level="ERROR")
    )


@respx.mock
async def test_metadata_strm_and_emby_end_to_end(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    mirror = tmp_path / "mirror"
    strm_dir = tmp_path / "strm"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, source_id, mirror_id, strm_id = await seed_library(
        database,
        media,
        mirror=mirror,
        strm_dir=strm_dir,
        metadata_target="both",
    )
    assert mirror_id is not None and strm_id is not None
    await seed_movie(
        database,
        library_id,
        metadata={"title": "A", "year": 2020, "poster_url": POSTER_URL},
    )
    await seed_emby(database, library_id=library_id)

    poster_route = respx.get(POSTER_URL).mock(
        return_value=httpx.Response(200, content=PNG_BYTES, headers={"content-type": "image/png"})
    )
    item_route = respx.post(f"{EMBY_BASE}/Items/item_9/Refresh").mock(
        return_value=httpx.Response(204)
    )
    media_route = respx.post(f"{EMBY_BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(204)
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(
            db,
            library_id=library_id,
            public_base_url="https://media.example",
        )
        roles = {op.role for op in await changeset_service.get_operations(db, changeset.id)}
        changeset_id = changeset.id
    assert {"movie_nfo", "poster", "strm"} <= roles

    await manager_for(database, tmp_path)._run("apply", changeset_id, None)

    source_dir = media / "Movies" / "A (2020)"
    assert (source_dir / "movie.nfo").exists()
    assert (source_dir / "folder.jpg").read_bytes() == PNG_BYTES
    mirror_dir = mirror / "Mirror" / "Movies" / "A (2020)"
    assert (mirror_dir / "movie.nfo").exists()
    assert (mirror_dir / "folder.jpg").read_bytes() == PNG_BYTES

    nfo = (source_dir / "movie.nfo").read_text(encoding="utf-8")
    assert "<title>A</title>" in nfo
    assert "<year>2020</year>" in nfo

    strm_path = strm_dir / "STRM" / "Movies" / "A (2020)" / "A (2020).strm"
    reference = strm_path.read_text(encoding="utf-8").strip()
    assert reference.startswith("https://media.example/api/stream/")
    claims = verify_token(reference.removeprefix("https://media.example/api/stream/"))
    assert claims.endpoint_id == source_id
    assert claims.logical_path == "/Movies/A (2020)/A (2020).mkv"

    # Source and mirror share the same poster URL; one apply run downloads it once.
    assert poster_route.call_count == 1
    # A mapped ItemId refreshes immediately; path reporting is the fallback
    # because Jellyfin's realtime monitor debounces it by LibraryMonitorDelay.
    assert item_route.called
    assert not media_route.called

    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
    assert stored is not None and stored.status == "applied"


@respx.mock
async def test_emby_failure_does_not_affect_apply(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id, _, _, _ = await seed_library(
        database, media, metadata_target="source"
    )
    await seed_movie(database, library_id)
    await seed_emby(database, library_id=library_id, item_id=None)
    respx.post(f"{EMBY_BASE}/Library/Media/Updated").mock(
        return_value=httpx.Response(500, text="boom")
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        changeset_id = changeset.id

    await manager_for(database, tmp_path)._run("apply", changeset_id, None)

    assert (media / "Movies" / "A (2020)" / "movie.nfo").exists()
    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
    assert stored is not None and stored.status == "applied"


def test_stream_token_redirects_through_openlist_adapter(tmp_path: Path) -> None:
    settings = Settings(
        data_dir=tmp_path / "app", secret_key="route-secret", log_level="ERROR"
    )
    app = create_app(settings)
    with TestClient(app) as client:
        setup = client.post(
            "/api/auth/setup", json={"username": "admin", "password": "pw"}
        )
        assert setup.status_code == 201, setup.text
        csrf = client.get("/api/auth/me").json()["csrf_token"]
        created = client.post(
            "/api/endpoints",
            json={
                "name": "openlist",
                "kind": "openlist",
                "base_url": "http://openlist.local",
                "root_path": "/",
                "credentials": {"token": "token"},
            },
            headers={"X-CSRF-Token": csrf},
        )
        assert created.status_code == 201, created.text
        endpoint_id = created.json()["id"]
        token = create_token(endpoint_id, "/Movies/A.mkv")

        with respx.mock:
            route = respx.post("http://openlist.local/api/fs/get").mock(
                return_value=httpx.Response(
                    200,
                    json={
                        "code": 200,
                        "message": "",
                        "data": {
                            "name": "A.mkv",
                            "is_dir": False,
                            "size": 5,
                            "modified": "2023-11-14T22:13:20Z",
                            "raw_url": "/d?path=%2FMovies%2FA.mkv",
                        },
                    },
                )
            )
            response = client.get(f"/api/stream/{token}", follow_redirects=False)

        assert route.called
        assert response.status_code == 302
        assert response.headers["location"] == (
            "http://openlist.local/d?path=%2FMovies%2FA.mkv"
        )
        assert response.headers["cache-control"] == "no-store"
