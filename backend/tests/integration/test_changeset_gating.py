"""Integration tests for changeset gate classification and stats (M5 Task 3)."""

import os
from pathlib import Path

import pytest
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.db.session import Database
from app.services import changeset_service


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'gate.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def write(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"video")
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


async def seed(
    database: Database, media: Path, *, apply_policy: str = "auto"
) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url=str(media), root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            apply_policy=apply_policy,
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
    status: str = "matched",
    year: int = 2026,
) -> str:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            kind="movie",
            source_path=f"/{name}",
            parsed_title=name,
            year=year,
            status=status,
            confidence=confidence,
            metadata_json={"title": name, "year": year},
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


def gate_of(operation) -> str | None:
    return (operation.payload_json or {}).get("gate")


async def test_auto_library_classifies_ops_and_stats(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "B" / "old.mkv")
    library_id = await seed(database, media)
    high_id = await add_movie(database, library_id, name="A", confidence=95)
    low_id = await add_movie(database, library_id, name="B", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)

    high_video = next(
        op for op in operations if op.item_id == high_id and op.kind == "move"
    )
    low_video = next(
        op for op in operations if op.item_id == low_id and op.kind == "move"
    )
    assert gate_of(high_video) == "auto"
    assert gate_of(low_video) == "review"
    assert changeset.stats_json["auto"] >= 1
    assert changeset.stats_json["review"] >= 1
    assert changeset.stats_json["auto"] + changeset.stats_json["review"] == sum(
        1 for op in operations if op.status == "pending"
    )


async def test_review_all_never_auto(database: Database, tmp_path: Path) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media, apply_policy="review_all")
    await add_movie(database, library_id, name="A", confidence=100)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)

    assert changeset.stats_json["auto"] == 0
    assert changeset.stats_json["review"] == changeset.stats_json["selected"]
    assert all(
        gate_of(op) == "review" for op in operations if op.status == "pending"
    )


async def test_stats_keep_classification_after_apply(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    write(media / "Movies" / "B" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", confidence=95)
    low_id = await add_movie(database, library_id, name="B", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)
        auto_before = changeset.stats_json["auto"]
        review_before = changeset.stats_json["review"]
        high_video = next(
            op for op in operations if op.kind == "move" and op.confidence == 95
        )
        high_video.status = "applied"
        await db.commit()

        low_video = next(
            op for op in operations if op.kind == "move" and op.item_id == low_id
        )
        await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=low_video.id,
            target_path="/B (2026)/renamed.mkv",
            target_provided=True,
        )
        await db.refresh(changeset)

    assert changeset.stats_json["auto"] == auto_before
    assert changeset.stats_json["review"] == review_before


async def test_edit_pending_op_on_partially_applied_changeset(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)
        video = next(op for op in operations if op.kind == "move")
        changeset.status = "partially_applied"
        await db.commit()

        updated = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            target_path="/A (2026)/edited.mkv",
            target_provided=True,
        )

    assert updated.id == video.id
    assert updated.status in {"pending", "failed"}


async def test_toggle_persists_gate(database: Database, tmp_path: Path) -> None:
    from app.db.models import ChangeOp

    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)
        video = next(op for op in operations if op.kind == "move")
        await changeset_service.update_operation(
            db, changeset_id=changeset.id, operation_id=video.id, enabled=False
        )
        await changeset_service.update_operation(
            db, changeset_id=changeset.id, operation_id=video.id, enabled=True
        )
        video_id = video.id

    async with database.session_factory() as db:
        stored = await db.get(ChangeOp, video_id)
    assert stored is not None
    assert (stored.payload_json or {}).get("gate") == "review"


async def test_failed_operation_can_be_edited(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", confidence=70)
    await add_movie(database, library_id, name="B", confidence=70)
    # Point B's file at a missing path so plan-time preflight fails it while A
    # keeps the changeset creatable.
    async with database.session_factory() as db:
        from app.db.models import MediaFile
        from sqlalchemy import update

        await db.execute(
            update(MediaFile)
            .where(MediaFile.path == "/B/old.mkv")
            .values(path="/B/missing.mkv")
        )
        await db.commit()
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)
        failed = next(op for op in operations if op.status == "failed")
        updated = await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=failed.id,
            target_path="/B/fixed.mkv",
            target_provided=True,
        )

    assert updated.id == failed.id
    assert updated.status == "failed"


async def test_edit_preserves_gate_after_threshold_change(
    database: Database, tmp_path: Path
) -> None:
    from app.db.models import ChangeOp, Library

    media = tmp_path / "media"
    write(media / "Movies" / "A" / "old.mkv")
    library_id = await seed(database, media)
    await add_movie(database, library_id, name="A", confidence=70)

    async with database.session_factory() as db:
        changeset = await changeset_service.create_changeset(db, library_id=library_id)
        operations = await changeset_service.get_operations(db, changeset.id)
        video = next(op for op in operations if op.kind == "move")
        auto_before = changeset.stats_json["auto"]
        library = await db.get(Library, library_id)
        assert library is not None
        library.auto_threshold = 50
        library.review_threshold = 40
        await db.commit()
        await changeset_service.update_operation(
            db,
            changeset_id=changeset.id,
            operation_id=video.id,
            target_path="/A (2026)/edited.mkv",
            target_provided=True,
        )
        video_id = video.id
        changeset_id = changeset.id
        auto_after_update = changeset.stats_json["auto"]

    async with database.session_factory() as db:
        stored = await db.get(ChangeOp, video_id)
        refreshed = await db.get(type(changeset), changeset_id)
    assert stored is not None and (stored.payload_json or {}).get("gate") == "review"
    assert refreshed is not None and refreshed.stats_json["auto"] == auto_before
    assert auto_after_update == auto_before


async def test_concurrent_begin_apply_claims_one_library(
    database: Database, tmp_path: Path
) -> None:
    import asyncio

    from app.core.errors import AppError, ErrorCode
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library

    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
        )
        db.add(library)
        await db.flush()
        changesets = []
        for _ in range(2):
            changeset = ChangeSet(
                library_id=library.id, status="planned", policy="review_all", stats_json={}
            )
            db.add(changeset)
            await db.flush()
            db.add(
                ChangeOp(
                    changeset_id=changeset.id,
                    kind="mkdir",
                    target_path="/A",
                    payload_json={"gate": "review"},
                    status="pending",
                )
            )
            changesets.append(changeset.id)
        await db.commit()

    async def claim(changeset_id: str) -> Exception | None:
        async with database.session_factory() as session:
            try:
                await changeset_service.begin_apply(
                    session, changeset_id=changeset_id
                )
            except AppError as exc:
                return exc
        return None

    results = await asyncio.gather(*(claim(cid) for cid in changesets))

    errors = [result for result in results if isinstance(result, AppError)]
    assert len(errors) == 1
    assert errors[0].code is ErrorCode.LIBRARY_BUSY


async def test_retry_clears_terminal_timestamp(
    database: Database, tmp_path: Path
) -> None:
    from app.db.models import ChangeOp, ChangeSet, Endpoint, Library

    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url=str(tmp_path / "media"), root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies", endpoint_id=endpoint.id, root_path="/Movies", media_type="movie"
        )
        db.add(library)
        await db.flush()
        changeset = ChangeSet(
            library_id=library.id,
            status="failed",
            policy="review_all",
            stats_json={},
            applied_at="2026-01-01T00:00:00.000Z",
        )
        db.add(changeset)
        await db.flush()
        db.add(
            ChangeOp(
                changeset_id=changeset.id,
                kind="write_text",
                target_path="/retry.nfo",
                payload_json={"content": "<x />", "gate": "review", "enabled": True},
                status="failed",
                error="boom",
            )
        )
        await db.commit()

        retried, op_ids = await changeset_service.retry_changeset(
            db, changeset_id=changeset.id
        )

    assert op_ids
    assert retried.status == "applying"
    assert retried.applied_at is None
