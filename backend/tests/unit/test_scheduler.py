"""Scheduler service and trigger tests (M6 Task 2)."""

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from app.core.config import Settings
from app.db.models import Endpoint, Library
from app.db.session import Database
from app.workers.scheduler import SchedulerService, build_trigger


class FakeRunner:
    def wake(self) -> None:
        return None


class FakeApplyManager:
    def start_apply(self, *args: Any, **kwargs: Any) -> None:
        return None


def test_build_trigger_interval_and_cron() -> None:
    interval = build_trigger(
        {"enabled": True, "mode": "interval", "interval_minutes": 15}, "UTC"
    )
    assert interval is not None
    assert interval.interval == timedelta(minutes=15)

    cron = build_trigger(
        {"enabled": True, "mode": "cron", "cron": "*/5 * * * *"}, "Asia/Shanghai"
    )
    assert cron is not None

    assert build_trigger({"enabled": False}, "UTC") is None
    assert build_trigger({"enabled": True, "mode": "cron", "cron": "bad"}, "UTC") is None
    assert (
        build_trigger(
            {"enabled": True, "mode": "interval", "interval_minutes": 0}, "UTC"
        )
        is None
    )


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'scheduler.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def seed_library(
    database: Database, schedule: dict[str, Any], *, enabled: bool = True
) -> Library:
    async with database.session_factory() as db:
        endpoint = Endpoint(
            name="local", kind="local", base_url="/tmp/media", root_path="/"
        )
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="Movies",
            endpoint_id=endpoint.id,
            root_path="/Movies",
            media_type="movie",
            schedule_json=schedule,
            enabled=enabled,
        )
        db.add(library)
        await db.commit()
        return library


async def test_sync_library_adds_and_removes_jobs(
    database: Database, tmp_path: Path
) -> None:
    library = await seed_library(
        database,
        {"enabled": True, "mode": "interval", "interval_minutes": 30},
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is not None

    library.schedule_json = {"enabled": False}
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is None

    library.enabled = False
    library.schedule_json = {"enabled": True, "interval_minutes": 5}
    service.sync_library(library)
    assert service.scheduler.get_job(f"library:{library.id}") is None
    await service.stop()


async def test_start_rebuilds_jobs_and_stop(database: Database, tmp_path: Path) -> None:
    library = await seed_library(
        database, {"enabled": True, "mode": "interval", "interval_minutes": 30}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    await service.start()
    try:
        assert service.scheduler.running
        assert service.scheduler.get_job(f"library:{library.id}") is not None
    finally:
        await service.stop()
    assert not service.scheduler.running


async def test_start_respects_disabled_setting(
    database: Database, tmp_path: Path
) -> None:
    await seed_library(
        database, {"enabled": True, "mode": "interval", "interval_minutes": 30}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data",
            secret_key="scheduler-secret",
            log_level="ERROR",
            scheduler_enabled=False,
        ),
    )
    await service.start()
    try:
        assert not service.scheduler.running
    finally:
        await service.stop()


async def test_sync_library_warns_on_invalid_schedule(
    database: Database, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    library = await seed_library(
        database, {"enabled": True, "mode": "cron", "cron": "bad"}
    )
    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )

    with caplog.at_level("WARNING", logger="app.workers.scheduler"):
        service.sync_library(library)

    assert any("invalid" in record.message.lower() for record in caplog.records)
    await service.stop()


async def test_stop_cancels_tracked_jobs(database: Database, tmp_path: Path) -> None:
    import asyncio

    service = SchedulerService(
        database,
        runner=FakeRunner(),
        apply_manager=FakeApplyManager(),
        settings=Settings(
            data_dir=tmp_path / "data", secret_key="scheduler-secret", log_level="ERROR"
        ),
    )
    task = asyncio.create_task(asyncio.sleep(10))
    service._job_tasks.add(task)

    await service.stop()

    assert task.cancelled()
