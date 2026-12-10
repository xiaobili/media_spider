from pathlib import Path

import pytest
from app.adapters.base import close_adapter
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode, ValidationError
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.pipeline.executor import ChangesetExecutor, WriteCoordinator
from app.services import changeset_service, item_service
from app.services.backup_service import BackupStore
from app.services.endpoint_service import build_adapter
from sqlalchemy import select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'items.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def _seed_tree(database: Database) -> dict[str, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url="/media", root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="TV",
            endpoint_id=endpoint.id,
            root_path="/TV",
            media_type="tv",
        )
        db.add(library)
        await db.flush()
        show = MediaItem(
            library_id=library.id,
            kind="tv",
            source_path="/Show",
            parsed_title="Show",
            status="planned",
        )
        db.add(show)
        await db.flush()
        season = MediaItem(
            library_id=library.id,
            kind="season",
            parent_id=show.id,
            source_path="/Show/Season 01",
            season=1,
            status="planned",
        )
        db.add(season)
        await db.flush()
        episode = MediaItem(
            library_id=library.id,
            kind="episode",
            parent_id=season.id,
            source_path="/Show/Season 01/e01.mkv",
            season=1,
            episode_start=1,
            status="planned",
        )
        other = MediaItem(
            library_id=library.id,
            kind="movie",
            source_path="/Other/movie.mkv",
            parsed_title="Other",
            status="planned",
        )
        db.add_all([episode, other])
        await db.flush()
        await db.commit()
        return {
            "library": library.id,
            "show": show.id,
            "season": season.id,
            "episode": episode.id,
            "other": other.id,
        }


async def _add_changeset(
    database: Database,
    *,
    library_id: str,
    show_id: str,
    episode_id: str,
    other_id: str,
    status: str = "planned",
    op_status: str = "pending",
) -> dict[str, str]:
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id,
            status=status,
            policy="review_all",
            stats_json={},
        )
        db.add(changeset)
        await db.flush()
        mkdir = ChangeOp(
            changeset_id=changeset.id,
            kind="mkdir",
            target_path="/TV/Show",
            status=op_status,
            payload_json={},
        )
        move = ChangeOp(
            changeset_id=changeset.id,
            item_id=show_id,
            kind="move",
            role="video",
            source_path="/Show/video.mkv",
            target_path="/TV/Show/e01.mkv",
            status=op_status,
            payload_json={},
        )
        nfo = ChangeOp(
            changeset_id=changeset.id,
            item_id=episode_id,
            kind="write_text",
            role="episode_nfo",
            target_path="/TV/Show/Season 01/e01.nfo",
            status=op_status,
            payload_json={},
        )
        other = ChangeOp(
            changeset_id=changeset.id,
            item_id=other_id,
            kind="move",
            role="video",
            source_path="/Other/movie.mkv",
            target_path="/TV/Other/movie.mkv",
            status=op_status,
            payload_json={},
        )
        db.add_all([mkdir, move, nfo, other])
        await db.commit()
        return {
            "changeset": changeset.id,
            "mkdir": mkdir.id,
            "move": move.id,
            "nfo": nfo.id,
            "other": other.id,
        }


async def test_apply_item_selects_subtree_and_required_mkdir(
    database: Database,
) -> None:
    ids = await _seed_tree(database)
    ops = await _add_changeset(
        database,
        library_id=ids["library"],
        show_id=ids["show"],
        episode_id=ids["episode"],
        other_id=ids["other"],
    )

    async with database.session_factory() as db:
        changeset, op_ids = await item_service.apply_item(db, ids["show"])

    assert changeset.id == ops["changeset"]
    assert set(op_ids) == {ops["mkdir"], ops["move"], ops["nfo"]}


async def test_apply_item_from_episode_selects_whole_show(
    database: Database,
) -> None:
    ids = await _seed_tree(database)
    ops = await _add_changeset(
        database,
        library_id=ids["library"],
        show_id=ids["show"],
        episode_id=ids["episode"],
        other_id=ids["other"],
    )

    async with database.session_factory() as db:
        changeset, op_ids = await item_service.apply_item(db, ids["episode"])

    assert changeset.id == ops["changeset"]
    assert set(op_ids) == {ops["mkdir"], ops["move"], ops["nfo"]}


async def test_apply_item_without_pending_ops_raises_no_changes(
    database: Database,
) -> None:
    ids = await _seed_tree(database)

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await item_service.apply_item(db, ids["show"])

    assert error.value.code is ErrorCode.NO_CHANGES


async def test_undo_item_selects_applied_subtree_ops(database: Database) -> None:
    ids = await _seed_tree(database)
    ops = await _add_changeset(
        database,
        library_id=ids["library"],
        show_id=ids["show"],
        episode_id=ids["episode"],
        other_id=ids["other"],
        status="applied",
        op_status="applied",
    )

    async with database.session_factory() as db:
        changeset, op_ids = await item_service.undo_item(db, ids["show"])

    assert changeset.id == ops["changeset"]
    assert set(op_ids) == {ops["mkdir"], ops["move"], ops["nfo"]}
    assert ops["other"] not in op_ids


def _write(path: Path, size: int = 100, mtime_ms: int = 1_700_000_000_000) -> None:
    import os

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    os.utime(path, ns=(mtime_ms * 1_000_000, mtime_ms * 1_000_000))


async def _seed_movie_media(
    database: Database, media: Path
) -> tuple[str, str, str]:
    _write(media / "Movies" / "Movie" / "movie.mkv")
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
        )
        db.add(library)
        await db.flush()
        item = MediaItem(
            library_id=library.id,
            kind="movie",
            source_path="/Movie/movie.mkv",
            parsed_title="Movie",
            year=2026,
            status="applied",
        )
        db.add(item)
        await db.flush()
        db.add(
            MediaFile(
                item_id=item.id,
                path="/Movie/movie.mkv",
                role="video",
                size=100,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()
        return library.id, item.id, endpoint.id


async def test_rename_applied_movie_synthesizes_move_and_mkdir(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    library_id, item_id, endpoint_id = await _seed_movie_media(database, media)

    async with database.session_factory() as db:
        changeset, op_ids = await item_service.rename_item(
            db, item_id, "/Movies/NewDir/New Name.mkv"
        )
        operations = list(
            await db.scalars(
                select(ChangeOp).where(ChangeOp.changeset_id == changeset.id)
            )
        )

    assert changeset.status == "planned"
    assert {operation.kind for operation in operations} == {"mkdir", "move"}
    assert {operation.target_path for operation in operations} == {
        "/NewDir",
        "/NewDir/New Name.mkv",
    }

    settings = Settings(data_dir=tmp_path, secret_key="test", log_level="ERROR")
    async with database.session_factory() as db:
        await changeset_service.begin_apply(
            db, changeset_id=changeset.id, op_ids=op_ids
        )
        library = await db.get(Library, library_id)
        endpoint = await db.get(Endpoint, endpoint_id)
        assert library is not None and endpoint is not None
        adapter = build_adapter(endpoint)
        try:
            executor = ChangesetExecutor(
                database,
                library,
                endpoint,
                adapter,
                BackupStore(database, settings.backups_files_dir),
                WriteCoordinator(),
            )
            await executor.apply(changeset.id, op_ids)
        finally:
            await close_adapter(adapter)

    assert (media / "Movies" / "NewDir" / "New Name.mkv").exists()
    assert not (media / "Movies" / "Movie" / "movie.mkv").exists()


async def test_rename_same_directory_uses_rename_op(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)

    async with database.session_factory() as db:
        changeset, _ = await item_service.rename_item(
            db, item_id, "/Movies/Movie/New Name.mkv"
        )
        operations = list(
            await db.scalars(
                select(ChangeOp).where(ChangeOp.changeset_id == changeset.id)
            )
        )

    assert [operation.kind for operation in operations] == ["rename"]
    assert operations[0].target_path == "/Movie/New Name.mkv"


async def test_rename_appends_source_extension_when_target_has_unrelated_dot(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)

    async with database.session_factory() as db:
        changeset, _ = await item_service.rename_item(
            db, item_id, "/Movies/Movie/Spider-Man 2.1"
        )
        operations = list(
            await db.scalars(
                select(ChangeOp).where(ChangeOp.changeset_id == changeset.id)
            )
        )

    assert operations[-1].target_path == "/Movie/Spider-Man 2.1.mkv"


async def test_rename_rejects_tv_and_season(database: Database) -> None:
    ids = await _seed_tree(database)

    for item_id in (ids["show"], ids["season"]):
        async with database.session_factory() as db:
            with pytest.raises(AppError) as error:
                await item_service.rename_item(db, item_id, "/TV/x.mkv")
        assert error.value.code is ErrorCode.CONFLICT


async def test_rename_rejects_path_outside_root(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)

    async with database.session_factory() as db:
        with pytest.raises(ValidationError):
            await item_service.rename_item(db, item_id, "/Other/x.mkv")


async def test_rename_rejects_missing_or_multiple_video_files(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)
    async with database.session_factory() as db:
        media_file = await db.scalar(
            select(MediaFile).where(MediaFile.item_id == item_id)
        )
        assert media_file is not None
        db.add(
            MediaFile(
                item_id=item_id,
                path="/Movie/movie.4k.mkv",
                role="video",
                size=100,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()
        with pytest.raises(AppError) as error:
            await item_service.rename_item(db, item_id, "/Movies/Movie/new.mkv")
    assert error.value.code is ErrorCode.CONFLICT


async def test_rename_rejects_missing_video_file(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)
    async with database.session_factory() as db:
        media_file = await db.scalar(
            select(MediaFile).where(MediaFile.item_id == item_id)
        )
        assert media_file is not None
        await db.delete(media_file)
        await db.commit()
        with pytest.raises(AppError) as error:
            await item_service.rename_item(db, item_id, "/Movies/Movie/new.mkv")

    assert error.value.code is ErrorCode.CONFLICT


async def test_rename_to_current_path_returns_no_changes(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    _, item_id, _ = await _seed_movie_media(database, media)

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await item_service.rename_item(db, item_id, "/Movies/Movie/movie.mkv")

    assert error.value.code is ErrorCode.NO_CHANGES
