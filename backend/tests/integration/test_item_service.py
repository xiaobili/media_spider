from pathlib import Path

import pytest
from app.core.errors import AppError, ErrorCode
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaItem
from app.db.session import Database
from app.services import item_service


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
