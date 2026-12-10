"""M6 acceptance: scheduled automation, retry and webhook (Task 7)."""

import json
import os
from pathlib import Path
from typing import Any, ClassVar

import httpx
import pytest
import respx
from app.core.config import Settings
from app.core.time import utc_now_iso
from app.db.models import (
    ChangeOp,
    ChangeSet,
    Endpoint,
    Library,
    Run,
    Setting,
)
from app.db.session import Database
from app.domain.enums import MediaType
from app.providers.base import (
    CandidateData,
    EpisodeMeta,
    Metadata,
    ScrapeQuery,
    SeasonMetadata,
)
from app.services import automation_service, changeset_service, notification_service
from app.services.run_service import retry_run
from app.workers.apply_manager import ApplyManager
from app.workers.runner import Runner
from sqlalchemy import select

WEBHOOK = "https://hook.local/m6"


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'm6.db'}")
    await database.create_all()
    yield database
    await database.dispose()


class FakeProvider:
    name: ClassVar[str] = "tmdb"
    supported_types: ClassVar[set[MediaType]] = {
        MediaType.MOVIE,
        MediaType.TV,
        MediaType.ANIME,
    }

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        return [
            CandidateData(
                provider="tmdb",
                provider_id="1",
                title=query.titles[0],
                original_title=None,
                year=query.year,
                media_type=MediaType.MOVIE,
                rating=8.5,
            )
        ]

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        return Metadata(
            provider="tmdb",
            provider_id=provider_id,
            title="泥面人",
            original_title=None,
            year=2026,
        )

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        return SeasonMetadata(season=season)

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        return []

    async def aclose(self) -> None:
        return None


def write(path: Path, content: bytes = b"video") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, ns=(1_700_000_000_000 * 1_000_000, 1_700_000_000_000 * 1_000_000))


async def seed_library(database: Database, media: Path) -> str:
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
            provider_priority_json=["tmdb"],
            scan_options_json={"min_size_mb": 0},
            schedule_json={"enabled": True, "mode": "interval", "interval_minutes": 60},
        )
        db.add(library)
        await db.commit()
        return library.id


async def seed_webhook(database: Database) -> None:
    async with database.session_factory() as db:
        db.add(
            Setting(
                key=notification_service.SETTING_KEY,
                value_json={"webhook_url": WEBHOOK, "enabled": True},
            )
        )
        await db.commit()


def settings_for(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data", secret_key="m6-acceptance", log_level="ERROR"
    )


async def providers(_db: Any) -> dict[str, Any]:
    return {"tmdb": FakeProvider()}


@respx.mock
async def test_m6_new_file_is_automatically_organized_with_events(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "泥面人" / "泥面人.2026.mkv")
    library_id = await seed_library(database, media)
    await seed_webhook(database)
    route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
    settings = settings_for(tmp_path)
    runner = Runner(
        database, secret="test", provider_factory=providers, poll_interval=0.05
    )
    manager = ApplyManager(database, settings)
    runner.start()
    try:
        status = await automation_service.run_library_once(
            database,
            library_id=library_id,
            runner=runner,
            apply_manager=manager,
            settings=settings,
        )
    finally:
        await runner.stop()

    assert status == "completed"
    assert (media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()
    async with database.session_factory() as db:
        changesets = list(
            await db.scalars(
                select(ChangeSet).where(ChangeSet.library_id == library_id)
            )
        )
    assert len(changesets) == 1
    events = [
        json.loads(call.request.content)["event"] for call in route.calls
    ]
    assert "run.completed" in events
    assert "changeset.applied" in events


async def test_m6_failed_run_and_changeset_can_be_retried(
    database: Database, tmp_path: Path
) -> None:
    media = tmp_path / "media"
    write(media / "Movies" / "old.mkv")
    library_id = await seed_library(database, media)
    async with database.session_factory() as db:
        failed_run = Run(
            library_id=library_id,
            kind="identify",
            scan_mode="incremental",
            status="failed",
            stage="done",
            stats_json={},
            started_at=utc_now_iso(),
            finished_at=utc_now_iso(),
        )
        db.add(failed_run)
        changeset = ChangeSet(
            library_id=library_id, status="failed", policy="review_all", stats_json={}
        )
        db.add(changeset)
        await db.flush()
        op = ChangeOp(
            changeset_id=changeset.id,
            kind="write_text",
            role="movie_nfo",
            target_path="/retry.nfo",
            payload_json={
                "content": "<movie />",
                "reason": "retry",
                "gate": "review",
                "enabled": True,
            },
            status="failed",
            error="boom",
        )
        db.add(op)
        await db.commit()
        failed_run_id = failed_run.id
        changeset_id = changeset.id
        op_id = op.id

        op_ids = await changeset_service.reset_failed_operations(
            db, changeset_id=changeset_id
        )
        await changeset_service.begin_apply(
            db, changeset_id=changeset_id, op_ids=op_ids
        )
    assert op_ids == [op_id]

    manager = ApplyManager(database, settings_for(tmp_path))
    await manager._run("apply", changeset_id, op_ids)

    async with database.session_factory() as db:
        stored = await db.get(ChangeSet, changeset_id)
        new_run = await retry_run(db, run_id=failed_run_id, max_concurrent_runs=1)
    assert stored is not None and stored.status == "applied"
    assert (media / "Movies" / "retry.nfo").exists()
    assert new_run.id != failed_run_id
    assert new_run.status == "queued"
