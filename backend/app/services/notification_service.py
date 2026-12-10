"""Best-effort webhook notifications for terminal states (M6)."""

import logging
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import utc_now_iso
from app.db.models import Setting
from app.db.session import Database

SETTING_KEY = "notifications"
TIMEOUT_SECONDS = 5.0

logger = logging.getLogger(__name__)

_CHANGESET_EVENTS = {
    "applied": "changeset.applied",
    "partially_applied": "changeset.partially_applied",
    "failed": "changeset.failed",
    "undone": "changeset.undone",
}


@dataclass(slots=True)
class NotificationConfig:
    webhook_url: str | None = None
    enabled: bool = True


def configured(config: NotificationConfig) -> bool:
    return bool(config.webhook_url and config.enabled)


def changeset_event(status: str) -> str | None:
    return _CHANGESET_EVENTS.get(status)


async def load_config(db: AsyncSession) -> NotificationConfig:
    row = await db.get(Setting, SETTING_KEY)
    if row is None or not isinstance(row.value_json, dict):
        return NotificationConfig()
    value = row.value_json
    url = value.get("webhook_url")
    enabled = value.get("enabled", True)
    return NotificationConfig(
        webhook_url=url if isinstance(url, str) and url else None,
        enabled=bool(enabled),
    )


async def save_config(db: AsyncSession, config: NotificationConfig) -> None:
    payload = {"webhook_url": config.webhook_url, "enabled": config.enabled}
    row = await db.get(Setting, SETTING_KEY)
    if row is None:
        db.add(Setting(key=SETTING_KEY, value_json=payload))
    else:
        row.value_json = payload
    await db.commit()


async def send_test(config: NotificationConfig) -> tuple[bool, str | None]:
    """POST one test event and report the result to the caller."""
    if not configured(config) or not config.webhook_url:
        return False, "未配置可用的 webhook"
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(
                config.webhook_url,
                json={"event": "notification.test", "occurred_at": utc_now_iso()},
            )
            response.raise_for_status()
    except Exception as exc:
        return False, str(exc) or exc.__class__.__name__
    return True, None


async def notify(database: Database, event: str, payload: dict[str, Any]) -> None:
    """POST one event; any failure is logged and never propagated."""
    try:
        async with database.session_factory() as db:
            config = await load_config(db)
        if not configured(config) or not config.webhook_url:
            return
        body = {**payload, "event": event, "occurred_at": utc_now_iso()}
        async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS) as client:
            response = await client.post(config.webhook_url, json=body)
            if not 200 <= response.status_code < 300:
                raise httpx.HTTPStatusError(
                    f"webhook returned HTTP {response.status_code}",
                    request=response.request,
                    response=response,
                )
    except Exception:
        logger.warning(
            "webhook notification failed",
            exc_info=True,
            extra={"event": "notification.failed", "notification_event": event},
        )
