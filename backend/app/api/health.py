"""Health check endpoint (no authentication)."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Request
from sqlalchemy import func, select, text

from app.api.schemas import HealthDTO
from app.db.migrate import current_revision, head_revision
from app.db.models import User
from app.db.session import Database

router = APIRouter(prefix="/api", tags=["health"])

MigrationState = Literal["current", "pending", "failed"]


def _migration_state(database_url: str) -> MigrationState:
    try:
        head = head_revision()
        current = current_revision(database_url)
    except Exception:
        return "failed"
    if head is None:
        return "failed"
    return "current" if current == head else "pending"


async def _needs_setup(database: Database) -> bool:
    async with database.session_factory() as session:
        count = await session.scalar(select(func.count()).select_from(User))
    return not count


@router.get("/health", response_model=HealthDTO)
async def health(request: Request) -> HealthDTO:
    settings = request.app.state.settings
    database: Database = request.app.state.database

    db_ok = True
    try:
        async with database.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
    except Exception:
        db_ok = False

    migrations: MigrationState = "failed"
    needs_setup = True
    if db_ok:
        migrations = await asyncio.to_thread(_migration_state, settings.database_url)
        try:
            needs_setup = await _needs_setup(database)
        except Exception:
            needs_setup = True
            migrations = "failed"

    runner = getattr(request.app.state, "runner", None)
    worker = runner.status if runner is not None else request.app.state.worker_status
    healthy = db_ok and migrations == "current"

    return HealthDTO(
        status="ok" if healthy else "degraded",
        version=request.app.state.version,
        db="ok" if db_ok else "error",
        migrations=migrations,
        worker=worker,
        needs_setup=needs_setup,
    )
