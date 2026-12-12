import asyncio
from datetime import timedelta
from pathlib import Path

from app.core.time import to_iso, utc_now
from app.db.models import User
from app.db.session import Database
from app.services import auth_service
from sqlalchemy import select, text


async def test_authenticate_token_survives_locked_last_seen_write(
    tmp_path: Path,
) -> None:
    """A best-effort last_seen_at touch must not fail authentication.

    SQLite allows one writer. When another writer holds the lock past the busy
    timeout, the touch fails; the request must still authenticate and the
    session must stay usable for the rest of the request.
    """
    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'auth.db'}", busy_timeout_ms=100
    )
    await database.create_all()
    try:
        async with database.session_factory() as db:
            user = await auth_service.create_user(db, "admin", "pw")
            session, raw_token, csrf_token = await auth_service.create_session(
                db, user, 7
            )
            session.last_seen_at = to_iso(utc_now() - timedelta(minutes=5))
            await db.commit()
            user_id = user.id

        holding = asyncio.Event()
        release = asyncio.Event()

        async def hold_write_lock() -> None:
            async with database.session_factory() as db:
                await db.execute(text("UPDATE users SET username = username"))
                holding.set()
                await release.wait()
                await db.commit()

        holder = asyncio.create_task(hold_write_lock())
        await asyncio.wait_for(holding.wait(), timeout=5)
        try:
            async with database.session_factory() as db:
                authenticated = await auth_service.authenticate_token(db, raw_token)

                assert authenticated is not None
                found_user, found_session = authenticated
                assert found_user.id == user_id
                assert found_session.csrf_token == csrf_token
                assert await db.scalar(select(User).where(User.id == user_id))
        finally:
            release.set()
            await asyncio.wait_for(holder, timeout=5)
    finally:
        await database.dispose()
