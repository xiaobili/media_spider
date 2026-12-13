import asyncio
import os
from dataclasses import replace
from pathlib import Path

import app.services.scan_service as scan_service
import pytest
from app.db.models import Endpoint, Library, MediaFile, MediaItem, Run
from app.db.session import Database
from app.domain.enums import Layout
from app.services.scan_service import ScanService, ScanStats
from sqlalchemy import select, text


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'scan.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path, content: bytes, mtime_ms: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def seed_library(
    database: Database,
    media_root: Path,
    *,
    root_path: str = "/TV",
    media_type: str = "tv",
) -> tuple[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"local-{media_type}",
            kind="local",
            base_url=str(media_root),
            root_path="/",
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name=f"lib-{media_type}",
            endpoint_id=endpoint.id,
            root_path=root_path,
            media_type=media_type,
            scan_options_json={"min_size_mb": 0},
        )
        db.add(library)
        await db.commit()
        return endpoint.id, library.id


async def run_scan(
    database: Database,
    library_id: str,
    endpoint_id: str,
    *,
    scan_mode: str = "incremental",
    scope_item_id: str | None = None,
) -> ScanStats:
    async with database.session_factory() as db:
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        run = Run(
            library_id=library_id,
            scan_mode=scan_mode,
            status="running",
            scope_item_id=scope_item_id,
        )
        db.add(run)
        await db.commit()
        return await ScanService(db).execute(run, library, endpoint)


async def items_of(database: Database, library_id: str, kind: str) -> list[MediaItem]:
    async with database.session_factory() as db:
        return list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library_id, MediaItem.kind == kind
                )
            )
        )


async def files_of(database: Database, library_id: str) -> list[MediaFile]:
    async with database.session_factory() as db:
        return list(
            await db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(MediaItem.library_id == library_id)
            )
        )


async def test_first_scan_builds_series_tree(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    write(base / "e01.srt", b"sub", 1_700_000_000_003)
    endpoint_id, library_id = await seed_library(database, media)

    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.scanned == 3
    assert stats.processed == 2
    assert stats.parsed == 2
    assert stats.skipped == 0
    shows = await items_of(database, library_id, "tv")
    seasons = await items_of(database, library_id, "season")
    episodes = await items_of(database, library_id, "episode")
    assert [item.source_path for item in shows] == ["/Show"]
    assert [item.source_path for item in seasons] == ["/Show/Season 01"]
    assert {item.source_path for item in episodes} == {
        "/Show/Season 01/e01.mkv",
        "/Show/Season 01/e02.mkv",
    }
    assert all(item.status == "parsed" for item in episodes)

    files = await files_of(database, library_id)
    assert len(files) == 3
    subtitle = next(item for item in files if item.role == "subtitle")
    e01 = next(item for item in episodes if item.source_path.endswith("e01.mkv"))
    assert subtitle.item_id == e01.id


async def test_incremental_rescan_skips_unchanged(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.processed == 0
    assert stats.skipped == 2
    assert len(await items_of(database, library_id, "episode")) == 2
    assert len(await files_of(database, library_id)) == 2


async def test_new_episode_is_added(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    write(base / "e03.mkv", b"v3", 1_700_000_000_003)
    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.processed == 1
    assert len(await items_of(database, library_id, "episode")) == 2


async def test_changed_file_updates_same_item(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)
    episodes_before = await items_of(database, library_id, "episode")
    target = next(item for item in episodes_before if item.source_path.endswith("e02.mkv"))

    write(base / "e02.mkv", b"v2-longer", 1_700_000_000_099)
    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.processed == 1
    episodes_after = await items_of(database, library_id, "episode")
    assert len(episodes_after) == 2
    e02 = next(
        item for item in episodes_after if item.source_path.endswith("e02.mkv")
    )
    assert e02.id == target.id
    files = await files_of(database, library_id)
    changed_file = next(file for file in files if file.path.endswith("e02.mkv"))
    assert changed_file.size == len(b"v2-longer")


async def test_deleted_episode_marks_missing(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    (base / "e02.mkv").unlink()
    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.missing == 1
    episodes = await items_of(database, library_id, "episode")
    statuses = {item.source_path: item.status for item in episodes}
    assert statuses["/Show/Season 01/e02.mkv"] == "missing"
    assert statuses["/Show/Season 01/e01.mkv"] == "parsed"
    shows = await items_of(database, library_id, "tv")
    assert shows[0].status == "parsed"


async def test_all_episodes_deleted_marks_parents_missing(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    (base / "e01.mkv").unlink()
    await run_scan(database, library_id, endpoint_id)

    assert (await items_of(database, library_id, "tv"))[0].status == "missing"
    assert (await items_of(database, library_id, "season"))[0].status == "missing"
    assert (await items_of(database, library_id, "episode"))[0].status == "missing"


async def test_external_rename_is_merged(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)
    before = await items_of(database, library_id, "episode")
    target = next(item for item in before if item.source_path.endswith("e01.mkv"))

    os.rename(base / "e01.mkv", base / "e01-renamed.mkv")
    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.merged == 1
    after = await items_of(database, library_id, "episode")
    assert len(after) == 2
    renamed = next(item for item in after if item.source_path.endswith("e01-renamed.mkv"))
    assert renamed.id == target.id
    files = await files_of(database, library_id)
    assert any(file.path.endswith("e01-renamed.mkv") for file in files)
    assert not any(file.path.endswith("e01.mkv") for file in files)


async def test_scan_heals_duplicate_file_rows_at_same_path(
    database: Database, tmp_path: Path
) -> None:
    """A stale duplicate file row must not make the scan crash.

    Older scans (or a reclassification between scans) can leave two
    ``media_files`` rows on one path, one of them attached to a parent item.
    When the file changes, ``_upsert_file`` re-attaches that row to the
    episode item that already owns a row at the same path, and the unique
    ``(item_id, path)`` constraint fires on flush. The scan must collapse the
    stale row instead of failing.
    """
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    episode = (await items_of(database, library_id, "episode"))[0]
    path = "/Show/Season 01/e01.mkv"

    async with database.session_factory() as db:
        # A stale row left by an older classification. The id is newer than
        # the episode's, so query order makes this the row the scan picks up.
        stale_item = MediaItem(
            library_id=library_id,
            kind="tv",
            source_path="/Stale",
            status="parsed",
        )
        db.add(stale_item)
        await db.flush()
        db.add(
            MediaFile(
                item_id=stale_item.id,
                path=path,
                role="video",
                size=1,
                mtime_ms=1,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()

    write(base / "e01.mkv", b"v2-changed", 1_700_000_000_100)
    stats = await run_scan(database, library_id, endpoint_id)
    assert stats.processed == 1

    async with database.session_factory() as db:
        rows = list(await db.scalars(select(MediaFile).where(MediaFile.path == path)))
    assert len(rows) == 1
    assert rows[0].item_id == episode.id


async def test_scope_scan_does_not_touch_other_shows(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "ShowA" / "e01.mkv", b"a1", 1_700_000_000_001)
    write(media / "TV" / "ShowB" / "e01.mkv", b"b1", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)
    shows = await items_of(database, library_id, "tv")
    show_a = next(item for item in shows if item.source_path == "/ShowA")

    write(media / "TV" / "ShowB" / "e02.mkv", b"b2", 1_700_000_000_003)
    stats = await run_scan(
        database, library_id, endpoint_id, scope_item_id=show_a.id
    )

    assert stats.processed == 0
    episodes = await items_of(database, library_id, "episode")
    assert len([item for item in episodes if item.parent_id == show_a.id]) == 1
    show_b = next(item for item in shows if item.source_path == "/ShowB")
    assert len([item for item in episodes if item.parent_id == show_b.id]) == 1

    (media / "TV" / "ShowA" / "e01.mkv").unlink()
    stats = await run_scan(
        database, library_id, endpoint_id, scope_item_id=show_a.id
    )
    assert stats.missing == 1
    refreshed = await items_of(database, library_id, "episode")
    scoped = next(
        item for item in refreshed if item.source_path == "/ShowA/e01.mkv"
    )
    assert scoped.status == "missing"


async def test_movie_library(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(
        media / "Movies" / "泥面人" / "2026.4KSDR.中英字幕.mp4",
        b"movie",
        1_700_000_000_001,
    )
    endpoint_id, library_id = await seed_library(
        database, media, root_path="/Movies", media_type="movie"
    )

    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.processed == 1
    movies = await items_of(database, library_id, "movie")
    assert len(movies) == 1
    assert movies[0].source_path == "/泥面人"
    assert movies[0].parsed_title == "泥面人"
    assert movies[0].year == 2026

    write(media / "Movies" / "泥面人" / "poster.jpg", b"jpg", 1_700_000_000_002)
    await run_scan(database, library_id, endpoint_id)
    assert len(await items_of(database, library_id, "movie")) == 1
    assert len(await files_of(database, library_id)) == 2


async def test_opening_is_ignored(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "TV" / "Show" / "NCED01.mkv", b"v", 1_700_000_000_001)
    endpoint_id, library_id = await seed_library(database, media)

    stats = await run_scan(database, library_id, endpoint_id)

    assert stats.processed == 0
    assert await items_of(database, library_id, "episode") == []
    assert await files_of(database, library_id) == []


@pytest.mark.parametrize("repair_mode", ["incremental", "full"])
async def test_scan_rebuilds_stale_season_hierarchy(
    database: Database,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    repair_mode: str,
) -> None:
    """A parser upgrade must reclassify unchanged files on the next scan.

    Before the bracketed Chinese season directory was understood, this folder
    became a standalone show. Repairing it requires re-deriving the ancestry,
    not only updating the unchanged leaf; incremental scans must notice the
    drift too, because they otherwise skip the file forever.
    """
    media = tmp_path / "media"
    season_name = (
        "【第四季】4K.UHD蓝光原盘REMUX 杜比视界 内封精修简英双语&简中特效sup字幕"
    )
    season_dir = media / "TV" / "Show" / season_name
    episode_path = (
        season_dir
        / "S04E01.2160p.UHD.BluRay.REMUX.HEVC.DV.HDR.DTS-HD.MA.5.1.mkv"
    )
    write(episode_path, b"v1", 1_700_000_000_001)
    write(season_dir / "tvshow.nfo", b"nfo", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)

    real_parse_file = scan_service.parse_file

    def stale_parse(path: str, media_type):  # type: ignore[no-untyped-def]
        parsed = real_parse_file(path, media_type)
        if parsed.layout == Layout.TV_SEASON:
            folder = path.rpartition("/")[0].rpartition("/")[2]
            return replace(parsed, layout=Layout.TV_FLAT, title=folder)
        return parsed

    monkeypatch.setattr(scan_service, "parse_file", stale_parse)
    await run_scan(database, library_id, endpoint_id)

    season_path = f"/Show/{season_name}"
    stale_shows = await items_of(database, library_id, "tv")
    assert [item.source_path for item in stale_shows] == [season_path]
    assert await items_of(database, library_id, "season") == []
    stale_item_id = stale_shows[0].id

    monkeypatch.setattr(scan_service, "parse_file", real_parse_file)
    stats = await run_scan(
        database, library_id, endpoint_id, scan_mode=repair_mode
    )

    assert stats.processed == 1
    shows = await items_of(database, library_id, "tv")
    seasons = await items_of(database, library_id, "season")
    episodes = await items_of(database, library_id, "episode")
    assert [item.source_path for item in shows] == ["/Show"]
    assert shows[0].parsed_title == "Show"
    assert [item.source_path for item in seasons] == [season_path]
    assert seasons[0].id == stale_item_id
    assert seasons[0].season == 4
    assert seasons[0].parent_id == shows[0].id
    assert [item.source_path for item in episodes] == [
        f"{season_path}/S04E01.2160p.UHD.BluRay.REMUX.HEVC.DV.HDR.DTS-HD.MA.5.1.mkv"
    ]
    assert episodes[0].parent_id == seasons[0].id
    assert episodes[0].season == 4

    nfo = next(file for file in await files_of(database, library_id) if file.role == "nfo")
    assert nfo.item_id == seasons[0].id


async def test_full_scan_reprocesses_unchanged(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    base = media / "TV" / "Show" / "Season 01"
    write(base / "e01.mkv", b"v1", 1_700_000_000_001)
    write(base / "e02.mkv", b"v2", 1_700_000_000_002)
    endpoint_id, library_id = await seed_library(database, media)
    await run_scan(database, library_id, endpoint_id)

    stats = await run_scan(
        database, library_id, endpoint_id, scan_mode="full"
    )

    assert stats.processed == 2
    assert stats.skipped == 0
    assert len(await items_of(database, library_id, "episode")) == 2


async def test_scan_releases_write_lock_before_processing_next_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A scan must not hold SQLite's writer lock across per-item work.

    Parsing is CPU-bound and can take longer than another writer's
    ``busy_timeout``. The transaction from the previous item has to be
    committed before the next item is parsed, or a concurrent apply fails with
    "database is locked".
    """
    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'scan-busy.db'}", busy_timeout_ms=100
    )
    await database.create_all()
    try:
        media = tmp_path / "media"
        base = media / "TV" / "Show" / "Season 01"
        write(base / "Show - S01E01.mkv", b"v1", 1_700_000_000_001)
        write(base / "Show - S01E02.mkv", b"v2", 1_700_000_000_002)
        endpoint_id, library_id = await seed_library(database, media)

        second_item = asyncio.Event()
        release = asyncio.Event()
        calls = {"count": 0}
        original = ScanService._ensure_video_item

        async def ensure_video_item(
            self: ScanService, *args: object, **kwargs: object
        ) -> MediaItem:
            calls["count"] += 1
            if calls["count"] == 2:
                second_item.set()
                await release.wait()
            return await original(self, *args, **kwargs)  # type: ignore[arg-type]

        monkeypatch.setattr(ScanService, "_ensure_video_item", ensure_video_item)

        scan = asyncio.create_task(run_scan(database, library_id, endpoint_id))
        await asyncio.wait_for(second_item.wait(), timeout=5)
        try:
            async with database.session_factory() as db:
                await db.execute(text("UPDATE libraries SET name = name"))
                await db.commit()
        finally:
            release.set()
        await asyncio.wait_for(scan, timeout=10)
    finally:
        await database.dispose()
