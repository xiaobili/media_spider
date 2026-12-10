"""Webhook notification service tests (M6 Task 5)."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from app.db.models import Setting
from app.db.session import Database
from app.services import notification_service

WEBHOOK = "https://hook.local/events"


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'notify.db'}")
    await database.create_all()
    yield database
    await database.dispose()


async def seed_config(
    database: Database, *, url: str | None = WEBHOOK, enabled: bool = True
) -> None:
    async with database.session_factory() as db:
        row = await db.get(Setting, notification_service.SETTING_KEY)
        payload = {"webhook_url": url, "enabled": enabled}
        if row is None:
            db.add(Setting(key=notification_service.SETTING_KEY, value_json=payload))
        else:
            row.value_json = payload
        await db.commit()


@respx.mock
async def test_notify_posts_event_payload(database: Database) -> None:
    await seed_config(database)
    route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))

    await notification_service.notify(
        database, "run.completed", {"run_id": "run_1", "status": "completed"}
    )

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body["event"] == "run.completed"
    assert body["run_id"] == "run_1"
    assert body["status"] == "completed"
    assert "occurred_at" in body


@respx.mock
async def test_notify_skips_when_unconfigured_or_disabled(database: Database) -> None:
    await seed_config(database, url=None)
    route = respx.post(WEBHOOK).mock(return_value=httpx.Response(204))
    await notification_service.notify(database, "run.completed", {})
    assert not route.called

    await seed_config(database, enabled=False)
    await notification_service.notify(database, "run.completed", {})
    assert not route.called


@respx.mock
async def test_notify_swallows_http_failures(database: Database) -> None:
    await seed_config(database)
    respx.post(WEBHOOK).mock(return_value=httpx.Response(500, text="boom"))

    await notification_service.notify(database, "run.failed", {"run_id": "run_1"})


def test_changeset_event_mapping() -> None:
    assert notification_service.changeset_event("applied") == "changeset.applied"
    assert (
        notification_service.changeset_event("partially_applied")
        == "changeset.partially_applied"
    )
    assert notification_service.changeset_event("failed") == "changeset.failed"
    assert notification_service.changeset_event("undone") == "changeset.undone"
    assert notification_service.changeset_event("applying") is None


@respx.mock
async def test_notify_swallows_timeouts(database: Database) -> None:
    await seed_config(database)
    respx.post(WEBHOOK).mock(side_effect=httpx.ConnectTimeout("timeout"))

    await notification_service.notify(database, "run.failed", {"run_id": "run_1"})


@respx.mock
async def test_notify_treats_redirect_as_failure(
    database: Database, caplog: pytest.LogCaptureFixture
) -> None:
    await seed_config(database)
    respx.post(WEBHOOK).mock(return_value=httpx.Response(302))

    with caplog.at_level("WARNING", logger="app.services.notification_service"):
        await notification_service.notify(database, "run.completed", {"run_id": "run_1"})

    assert any("webhook" in record.message.lower() for record in caplog.records)
