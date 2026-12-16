"""M5 acceptance: confidence gating and the review queue (Task 6).

Covers design §2.1 and backend §7.8 / A.5: an auto library applies
high-confidence operations immediately, leaves lower-confidence work as an
editable/appliable exception queue, and never auto-applies hard-rule hits.
"""

import os
from pathlib import Path

import pytest
from app.core.config import Settings
from app.db.models import ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.services import changeset_service
from app.workers.apply_manager import ApplyManager


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'm5.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


async def seed(database: Database, media: Path) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            apply_policy="auto",
            auto_threshold=90,
            review_threshold=60,
        )
        db.add(library)
        await db.commit()
        return library.id


async def add_movie(
    database: Database,
    library_id: str,
    *,
    name: str,
    confidence: int,
    year: int = 2026,
    metadata_year: int = 2026,
) -> str:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="movie",
            source_path=f"/{name}",
            parsed_title=name,
            year=year,
            status="matched",
            confidence=confidence,
            metadata_json={"title": name, "year": metadata_year},
        )
        db.add(item)
        await db.flush()
        db.add(
            MediaFile(
                item_id=item.id,
                path=f"/{name}/old.mkv",
                role="video",
                size=5,
                mtime_ms=1_700_000_000_000,
                last_seen_at="2026-01-01T00:00:00.000Z",
            )
        )
        await db.commit()
        return item.id


def manager_for(database: Database, tmp_path: Path) -> ApplyManager:
    return ApplyManager(
        database,
        Settings(data_dir=tmp_path / "run", secret_key="m5-secret", log_level="ERROR"),
    )


async def test_m5_auto_gating_end_to_end(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "B" / "old.mkv")
    library_id = await seed(database, media)
    high_id = await add_movie(database, library_id, name="A", confidence=95)
    low_id = await add_movie(database, library_id, name="B", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        auto_ids = changeset_service.auto_operation_ids(
            await changeset_service.get_operations(db, changeset.id)
        )
        auto_before = changeset.stats_json["auto"]
        _, effective_auto = await changeset_service.begin_apply(
            db, changeset_id=changeset.id, op_ids=auto_ids
        )
        changeset_id = changeset.id

    assert auto_ids
    await manager_for(database, tmp_path)._run("apply", changeset_id, effective_auto)

    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
        operations = await changeset_service.get_operations(db, changeset_id)
    assert stored is not None and stored.status == "partially_applied"
    assert stored.stats_json["auto"] == auto_before
    assert (media / "Movies" / "A (2026)" / "A (2026).mkv").exists()
    assert (media / "Movies" / "B" / "old.mkv").exists()
    high_video = next(
        op for op in operations if op.item_id == high_id and op.kind == "move"
    )
    low_video = next(
        op for op in operations if op.item_id == low_id and op.kind == "move"
    )
    assert high_video.status == "applied"
    assert (high_video.payload_json or {})["gate"] == "auto"
    assert low_video.status == "pending"
    assert (low_video.payload_json or {})["gate"] == "review"

    # Review queue remains actionable: apply the remaining pending ops.
    async with database.session_factory() as db:
        remaining = changeset_service.auto_operation_ids(operations)
        pending = [
            op.id
            for op in operations
            if op.status == "pending" and (op.payload_json or {}).get("gate") == "review"
        ]
        _, effective_pending = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=pending
        )
    assert not remaining
    await manager_for(database, tmp_path)._run("apply", changeset_id, effective_pending)

    async with database.session_factory() as db:
        final = await db.get(ChangeSet, changeset_id)
    assert final is not None and final.status == "applied"
    assert (media / "Movies" / "B (2026)" / "B (2026).mkv").exists()
    assert final.stats_json["auto"] == auto_before


async def test_m5_hard_rule_blocks_auto(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(
        database,
        library_id,
        name="A",
        confidence=100,
        year=2020,
        metadata_year=2010,
    )

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)

    assert changeset.stats_json["auto"] == 0
    assert changeset_service.auto_operation_ids(operations) == []
    assert all(
        (op.payload_json or {}).get("gate") == "review"
        for op in operations
        if op.status == "pending"
    )
    assert (media / "Movies" / "A" / "old.mkv").exists()
