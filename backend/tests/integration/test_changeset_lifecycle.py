"""Lifecycle, dependency-closed selection, recovery and retry semantics."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from app.core.errors import AppError, ErrorCode
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library
from app.db.session import Database
from app.services import changeset_service
from sqlalchemy import select


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'lifecycle.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def _seed_library(database: Database, tmp_path: Path) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"local-{uuid4().hex}",
            kind="local",
            base_url=str(tmp_path / "media"),
            root_path="/",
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
        await db.commit()
        return library.id


async def _make_changeset(
    database: Database,
    library_id: str,
    *,
    status: str = "planned",
    operations: list[dict[str, Any]],
) -> tuple[str, dict[str, str]]:
    async with database.session_factory() as db:
        changeset = ChangeSet(
            library_id=library_id,
            status=status,
            policy="review_all",
            stats_json={},
        )
        db.add(changeset)
        await db.flush()
        ids: dict[str, str] = {}
        for index, spec in enumerate(operations):
            timestamp = f"2026-01-01T00:00:{index:02d}.000Z"
            operation = ChangeOp(
                changeset_id=changeset.id,
                item_id=spec.get("item_id"),
                kind=spec["kind"],
                role=spec.get("role"),
                source_path=spec.get("source_path"),
                target_path=spec.get("target_path"),
                payload_json=spec.get("payload", {}),
                status=spec.get("status", "pending"),
                error=spec.get("error"),
                created_at=timestamp,
                updated_at=timestamp,
            )
            db.add(operation)
            await db.flush()
            ids[spec["key"]] = operation.id
        await db.commit()
        return changeset.id, ids


def _mkdir_op(key: str, path: str, status: str = "pending", **extra: Any) -> dict[str, Any]:
    payload = extra.pop("payload", {})
    return {
        "key": key,
        "kind": "mkdir",
        "target_path": path,
        "status": status,
        "payload": payload,
        **extra,
    }


def _write_op(
    key: str,
    path: str,
    status: str = "pending",
    **extra: Any,
) -> dict[str, Any]:
    payload = {"content": "<x />"}
    payload.update(extra.pop("payload", {}))
    return {
        "key": key,
        "kind": "write_text",
        "role": "movie_nfo",
        "target_path": path,
        "status": status,
        "payload": payload,
        **extra,
    }


def _move_op(
    key: str,
    source: str,
    target: str,
    status: str = "pending",
    **extra: Any,
) -> dict[str, Any]:
    payload = extra.pop("payload", {})
    return {
        "key": key,
        "kind": "rename",
        "role": "video",
        "source_path": source,
        "target_path": target,
        "status": status,
        "payload": payload,
        **extra,
    }


async def test_begin_apply_expands_shared_mkdir_prerequisite(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("mkdir", "/TV/Show"),
            _write_op("write", "/TV/Show/e01.nfo"),
            _write_op("other", "/TV/Show/e02.nfo"),
        ],
    )

    async with database.session_factory() as db:
        changeset, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[ids["write"]]
        )

    assert changeset.status == "applying"
    assert effective == [ids["mkdir"], ids["write"]]
    assert ids["other"] not in effective


async def test_begin_apply_rejects_when_prerequisite_failed(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("mkdir", "/TV/Show", status="failed", error="boom"),
            _write_op("write", "/TV/Show/e01.nfo"),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.begin_apply(
                db, changeset_id=changeset_id, op_ids=[ids["write"]]
            )
        assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID
        assert ids["mkdir"] in error.value.message
        stored = await db.get(ChangeSet, changeset_id)
        assert stored is not None and stored.status == "planned"


async def test_begin_apply_rejects_disabled_skipped_prerequisite(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("mkdir", "/TV/Show", status="skipped", payload={"enabled": False}),
            _write_op("write", "/TV/Show/e01.nfo"),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.begin_apply(
                db, changeset_id=changeset_id, op_ids=[ids["write"]]
            )
    assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID
    assert ids["mkdir"] in error.value.message


async def test_begin_apply_allows_satisfied_skipped_and_applied_prerequisites(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("skipped", "/TV/Show", status="skipped", payload={"enabled": True}),
            _write_op("write", "/TV/Show/e01.nfo"),
        ],
    )

    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[ids["write"]]
        )
    assert effective == [ids["write"]]

    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("applied", "/TV/Other", status="applied"),
            _write_op("write", "/TV/Other/e01.nfo"),
        ],
    )
    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[ids["write"]]
        )
    assert effective == [ids["write"]]


async def test_begin_apply_expands_move_chain_predecessors(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            # m1 x->y, m2 y->z: m2 releases y before m1 occupies it.
            _move_op("m1", "/A/x.mkv", "/A/y.mkv"),
            _move_op("m2", "/A/y.mkv", "/A/z.mkv"),
        ],
    )

    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[ids["m1"]]
        )
    assert effective == [ids["m2"], ids["m1"]]

    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _move_op("m1", "/A/x.mkv", "/A/y.mkv"),
            _move_op("m2", "/A/y.mkv", "/A/z.mkv"),
        ],
    )
    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[ids["m2"]]
        )
    assert effective == [ids["m2"]]


async def test_begin_apply_rejects_unknown_or_non_pending_selection(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("mkdir", "/TV/Show", status="applied"),
            _write_op("write", "/TV/Show/e01.nfo"),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as unknown_error:
            await changeset_service.begin_apply(
                db, changeset_id=changeset_id, op_ids=["op_missing"]
            )
        assert unknown_error.value.code is ErrorCode.CHANGESET_STATE_INVALID
        with pytest.raises(AppError) as status_error:
            await changeset_service.begin_apply(
                db, changeset_id=changeset_id, op_ids=[ids["mkdir"]]
            )
        assert status_error.value.code is ErrorCode.CHANGESET_STATE_INVALID


async def test_begin_apply_empty_selection_includes_closure_of_all_pending(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        operations=[
            _mkdir_op("mkdir", "/TV/Show"),
            _write_op("write", "/TV/Show/e01.nfo"),
        ],
    )

    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=[]
        )
    assert effective == [ids["mkdir"], ids["write"]]


async def test_begin_undo_expands_dependent_chain(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="applied",
        operations=[
            _move_op("m1", "/A/x.mkv", "/A/y.mkv", status="applied"),
            _move_op("m2", "/A/y.mkv", "/A/z.mkv", status="applied"),
        ],
    )

    async with database.session_factory() as db:
        changeset, effective = await changeset_service.begin_undo(
            db, changeset_id=changeset_id, op_ids=[ids["m2"]]
        )
    assert changeset.status == "applying"
    assert effective == [ids["m1"], ids["m2"]]

    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="applied",
        operations=[
            _move_op("m1", "/A/x.mkv", "/A/y.mkv", status="applied"),
            _move_op("m2", "/A/y.mkv", "/A/z.mkv", status="applied"),
        ],
    )
    async with database.session_factory() as db:
        _, effective = await changeset_service.begin_undo(
            db, changeset_id=changeset_id, op_ids=[ids["m1"]]
        )
    assert effective == [ids["m1"]]


async def test_begin_undo_rejects_when_dependent_not_applied(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="partially_applied",
        operations=[
            _move_op("m1", "/A/x.mkv", "/A/y.mkv", status="pending"),
            _move_op("m2", "/A/y.mkv", "/A/z.mkv", status="applied"),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.begin_undo(
                db, changeset_id=changeset_id, op_ids=[ids["m2"]]
            )
        assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID
        assert ids["m1"] in error.value.message
        stored = await db.get(ChangeSet, changeset_id)
        assert stored is not None and stored.status == "partially_applied"


async def test_begin_undo_rejects_non_applied_selection(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="applied",
        operations=[
            _write_op("undo", "/TV/Show/e01.nfo", status="undone"),
            _write_op("failed", "/TV/Show/e02.nfo", status="failed"),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.begin_undo(
                db, changeset_id=changeset_id, op_ids=[ids["undo"]]
            )
        assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID


async def test_begin_undo_allows_undone_or_failed_dependents(
    database: Database, tmp_path: Path
) -> None:
    for dependent_status in ("undone", "failed"):
        library_id = await _seed_library(database, tmp_path)
        changeset_id, ids = await _make_changeset(
            database,
            library_id,
            status="partially_applied",
            operations=[
                _mkdir_op("mkdir", "/TV/Show", status="applied"),
                _write_op(
                    "child",
                    "/TV/Show/e01.nfo",
                    status=dependent_status,
                    error="boom" if dependent_status == "failed" else None,
                ),
            ],
        )

        async with database.session_factory() as db:
            changeset, effective = await changeset_service.begin_undo(
                db, changeset_id=changeset_id, op_ids=[ids["mkdir"]]
            )
        assert changeset.status == "applying"
        assert effective == [ids["mkdir"]]


async def test_recover_running_undo_returns_to_applied(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="applying",
        operations=[
            _move_op(
                "undo",
                "/A/x.mkv",
                "/A/y.mkv",
                status="running",
                payload={"action": "undo"},
            ),
            _move_op(
                "apply",
                "/A/a.mkv",
                "/A/b.mkv",
                status="running",
                payload={"action": "apply"},
            ),
        ],
    )

    async with database.session_factory() as db:
        recovered = await changeset_service.recover_interrupted_changesets(db)

    async with database.session_factory() as db:
        changeset = await db.get(ChangeSet, changeset_id)
        undo_op = await db.get(ChangeOp, ids["undo"])
        apply_op = await db.get(ChangeOp, ids["apply"])

    assert recovered == 1
    assert changeset is not None and changeset.status == "partially_applied"
    assert undo_op is not None and undo_op.status == "applied"
    assert undo_op.error == "撤销被中断，可重试"
    assert "action" not in undo_op.payload_json
    assert apply_op is not None and apply_op.status == "pending"
    assert apply_op.error is None
    assert "action" not in apply_op.payload_json


async def test_retry_ignores_undone_operations(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="partially_applied",
        operations=[
            _write_op("failed", "/TV/Show/e01.nfo", status="failed", error="boom"),
            _write_op(
                "undone",
                "/TV/Show/e02.nfo",
                status="undone",
                payload={"enabled": True},
            ),
        ],
    )

    async with database.session_factory() as db:
        changeset, retried_ids = await changeset_service.retry_changeset(
            db, changeset_id=changeset_id
        )
        operations = list(
            await db.scalars(
                select(ChangeOp).where(ChangeOp.changeset_id == changeset_id)
            )
        )

    assert changeset.status == "applying"
    assert retried_ids == [ids["failed"]]
    statuses = {operation.id: operation.status for operation in operations}
    assert statuses[ids["failed"]] == "pending"
    assert statuses[ids["undone"]] == "undone"
    assert changeset.stats_json["selected"] == 1


async def test_retry_rejects_disabled_skipped_prerequisite(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="failed",
        operations=[
            _mkdir_op(
                "mkdir",
                "/TV/Show",
                status="skipped",
                payload={"enabled": False},
            ),
            _write_op(
                "write",
                "/TV/Show/e01.nfo",
                status="failed",
                error="boom",
                payload={"enabled": True},
            ),
        ],
    )

    async with database.session_factory() as db:
        with pytest.raises(AppError) as error:
            await changeset_service.retry_changeset(
                db, changeset_id=changeset_id
            )
        assert error.value.code is ErrorCode.CHANGESET_STATE_INVALID
        assert ids["mkdir"] in error.value.message
        stored = await db.get(ChangeSet, changeset_id)
        failed_op = await db.get(ChangeOp, ids["write"])

    assert stored is not None and stored.status == "failed"
    assert failed_op is not None and failed_op.status == "failed"
    assert failed_op.error == "boom"


async def test_retry_allows_enabled_skipped_prerequisite(
    database: Database, tmp_path: Path
) -> None:
    library_id = await _seed_library(database, tmp_path)
    changeset_id, ids = await _make_changeset(
        database,
        library_id,
        status="failed",
        operations=[
            _mkdir_op(
                "mkdir",
                "/TV/Show",
                status="skipped",
                payload={"enabled": True},
            ),
            _write_op(
                "write",
                "/TV/Show/e01.nfo",
                status="failed",
                error="boom",
                payload={"enabled": True},
            ),
        ],
    )

    async with database.session_factory() as db:
        changeset, retried_ids = await changeset_service.retry_changeset(
            db, changeset_id=changeset_id
        )

    assert changeset.status == "applying"
    assert retried_ids == [ids["write"]]
