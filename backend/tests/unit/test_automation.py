"""Automation chain tests (M6 Task 3)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.db.models import Endpoint, Library
from app.db.session import Database
from app.services import automation_service, changeset_service, run_service


class FakeRunner:
    def __init__(self) -> None:
        self.woken = False

    def wake(self) -> None:
        self.woken = True


class FakeApplyManager:
    def __init__(self) -> None:
        self.applied: list[tuple[str, list[str]]] = []

    def start_apply(self, changeset_id: str, op_ids: list[str] | None = None) -> None:
        self.applied.append((changeset_id, list(op_ids or [])))


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'automation.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def seed_library(
    database: Database, *, apply_policy: str = "auto", enabled: bool = True
) -> str:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name=f"local-{uuid4().hex}", kind="local", base_url="/tmp/media", root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            apply_policy=apply_policy,
            enabled=enabled,
        )
        db.add(library)
        await db.commit()
        return library.id


def settings_for(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data", secret_key="automation-secret", log_level="ERROR"
    )


def patch_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    status: str = "completed",
    processed: int = 1,
) -> None:
    async def fake_create_run(_db: Any, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(id="run_1")

    async def fake_wait_for_run(*args: Any, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(
            id="run_1", status=status, stats_json={"processed": processed}
        )

    monkeypatch.setattr(run_service, "create_run", fake_create_run)
    monkeypatch.setattr(automation_service, "wait_for_run", fake_wait_for_run)


async def test_auto_chain_runs_plan_and_apply(
    monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path
) -> None:
    library_id = await seed_library(database)
    patch_run(monkeypatch)
    ops = [SimpleNamespace(id="op_1", status="pending", payload_json={"gate": "auto"})]

    async def fake_create_changeset(_db: Any, **kwargs: Any) -> SimpleNamespace:
        assert kwargs["library_id"] == library_id
        return SimpleNamespace(id="cs_1")

    async def fake_get_operations(_db: Any, _id: str) -> list[SimpleNamespace]:
        return ops

    async def fake_begin_apply(_db: Any, **kwargs: Any) -> tuple[Any, list[str]]:
        assert kwargs["op_ids"] == ["op_1"]
        return SimpleNamespace(id="cs_1"), ["op_1"]

    async def fake_wait_changeset(*args: Any, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(id="cs_1", status="applied")

    monkeypatch.setattr(changeset_service, "create_changeset", fake_create_changeset)
    monkeypatch.setattr(changeset_service, "get_operations", fake_get_operations)
    monkeypatch.setattr(changeset_service, "begin_apply", fake_begin_apply)
    monkeypatch.setattr(automation_service, "wait_for_changeset", fake_wait_changeset)
    runner = FakeRunner()
    manager = FakeApplyManager()

    status = await automation_service.run_library_once(
        database,
        library_id=library_id,
        runner=runner,
        apply_manager=manager,
        settings=settings_for(tmp_path),
    )

    assert status == "completed"
    assert runner.woken is True
    assert manager.applied == [("cs_1", ["op_1"])]


async def test_auto_chain_skips_when_no_changes_or_not_auto(
    monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path
) -> None:
    library_id = await seed_library(database)
    called = False

    async def fake_create_changeset(*args: Any, **kwargs: Any) -> SimpleNamespace:
        nonlocal called
        called = True
        return SimpleNamespace(id="cs_1")

    monkeypatch.setattr(changeset_service, "create_changeset", fake_create_changeset)

    patch_run(monkeypatch, processed=0)
    await automation_service.run_library_once(
        database,
        library_id=library_id,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=settings_for(tmp_path),
    )
    assert called is False

    review_id = await seed_library(database, apply_policy="review_all")
    patch_run(monkeypatch, processed=1)
    await automation_service.run_library_once(
        database,
        library_id=review_id,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=settings_for(tmp_path),
    )
    assert called is False


async def test_auto_chain_skips_when_open_changeset_exists(
    monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path
) -> None:
    library_id = await seed_library(database)
    patch_run(monkeypatch)

    async def open_changeset(*args: Any, **kwargs: Any) -> bool:
        return True

    called = False

    async def fake_create_changeset(*args: Any, **kwargs: Any) -> SimpleNamespace:
        nonlocal called
        called = True
        return SimpleNamespace(id="cs_1")

    monkeypatch.setattr(automation_service, "has_open_changeset", open_changeset)
    monkeypatch.setattr(changeset_service, "create_changeset", fake_create_changeset)

    await automation_service.run_library_once(
        database,
        library_id=library_id,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=settings_for(tmp_path),
    )

    assert called is False


async def test_busy_library_returns_none(
    monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path
) -> None:
    library_id = await seed_library(database)

    async def busy(_db: Any, **kwargs: Any) -> None:
        raise AppError(code=ErrorCode.LIBRARY_BUSY, message="busy")

    monkeypatch.setattr(run_service, "create_run", busy)
    runner = FakeRunner()

    status = await automation_service.run_library_once(
        database,
        library_id=library_id,
        runner=runner,
        apply_manager=FakeApplyManager(),
        settings=settings_for(tmp_path),
    )

    assert status is None
    assert runner.woken is False


async def test_wait_for_capacity_waits_for_global_run(
    database: Database, tmp_path: Path
) -> None:
    import asyncio

    from app.db.models import Run

    first = await seed_library(database)
    second = await seed_library(database)
    async with database.session_factory() as db:
        running = Run(
            library_id=first,
            kind="identify",
            scan_mode="incremental",
            status="running",
            stage="scan",
            stats_json={},
        )
        db.add(running)
        await db.commit()
        run_id = running.id

    async def finish_first() -> None:
        await asyncio.sleep(0.05)
        async with database.session_factory() as db:
            stored = await db.get(Run, run_id)
            assert stored is not None
            stored.status = "completed"
            await db.commit()

    finisher = asyncio.create_task(finish_first())
    try:
        ready = await automation_service.wait_for_capacity(
            database, second, max_wait_seconds=1.0
        )
    finally:
        await finisher
    assert ready is True

    async with database.session_factory() as db:
        db.add(
            Run(
                library_id=second,
                kind="identify",
                scan_mode="incremental",
                status="running",
                stage="scan",
                stats_json={},
            )
        )
        await db.commit()
    assert (
        await automation_service.wait_for_capacity(database, second, max_wait_seconds=0.1)
        is False
    )


async def test_wait_for_run_returns_none_when_row_disappears(
    database: Database, tmp_path: Path
) -> None:
    import asyncio

    from app.db.models import Run

    library_id = await seed_library(database)
    async with database.session_factory() as db:
        run = Run(
            library_id=library_id,
            kind="identify",
            scan_mode="incremental",
            status="running",
            stage="scan",
            stats_json={},
        )
        db.add(run)
        await db.commit()
        run_id = run.id
    async with database.session_factory() as db:
        stored = await db.get(Run, run_id)
        assert stored is not None
        await db.delete(stored)
        await db.commit()

    result = await asyncio.wait_for(
        automation_service.wait_for_run(database, run_id, poll_interval=0.01),
        timeout=0.5,
    )
    assert result is None


async def test_auto_chain_deletes_changeset_when_claim_fails(
    monkeypatch: pytest.MonkeyPatch, database: Database, tmp_path: Path
) -> None:
    library_id = await seed_library(database)
    patch_run(monkeypatch)
    ops = [SimpleNamespace(id="op_1", status="pending", payload_json={"gate": "auto"})]
    deleted: list[str] = []

    async def fake_create_changeset(_db: Any, **kwargs: Any) -> SimpleNamespace:
        return SimpleNamespace(id="cs_1")

    async def fake_get_operations(_db: Any, _id: str) -> list[SimpleNamespace]:
        return ops

    async def busy_claim(_db: Any, **kwargs: Any) -> None:
        raise AppError(code=ErrorCode.LIBRARY_BUSY, message="busy")

    async def fake_delete(_database: Any, changeset_id: str) -> None:
        deleted.append(changeset_id)

    monkeypatch.setattr(changeset_service, "create_changeset", fake_create_changeset)
    monkeypatch.setattr(changeset_service, "get_operations", fake_get_operations)
    monkeypatch.setattr(changeset_service, "begin_apply", busy_claim)
    monkeypatch.setattr(changeset_service, "delete_changeset", fake_delete)
    monkeypatch.setattr(automation_service, "has_open_changeset", lambda *a, **k: _false())

    status = await automation_service.run_library_once(
        database,
        library_id=library_id,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=settings_for(tmp_path),
    )

    assert status == "completed"
    assert deleted == ["cs_1"]


async def _false() -> bool:
    return False
