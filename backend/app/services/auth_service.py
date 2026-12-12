"""Authentication, session lifecycle and first-run setup."""

import logging
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.crypto import (
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    verify_password,
)
from app.core.time import parse_iso, to_iso, utc_now
from app.db.models import SessionRow, User

logger = logging.getLogger(__name__)

IDLE_TIMEOUT = timedelta(hours=24)
LAST_SEEN_REFRESH = timedelta(minutes=1)
SESSION_COOKIE = "ms_session"


async def count_users(db: AsyncSession) -> int:
    count = await db.scalar(select(func.count()).select_from(User))
    return int(count or 0)


async def needs_setup(db: AsyncSession) -> bool:
    return await count_users(db) == 0


async def get_user_by_username(db: AsyncSession, username: str) -> User | None:
    return await db.scalar(select(User).where(User.username == username))


async def create_user(db: AsyncSession, username: str, password: str) -> User:
    user = User(username=username, password_hash=hash_password(password))
    db.add(user)
    await db.flush()
    return user


async def bootstrap_admin(
    db: AsyncSession, username: str, password: str | None
) -> User | None:
    if password is None or await count_users(db) > 0:
        return None
    user = await create_user(db, username, password)
    await db.commit()
    return user


def _expires_at(session_days: int) -> str:
    return to_iso(utc_now() + timedelta(days=session_days))


async def create_session(
    db: AsyncSession, user: User, session_days: int
) -> tuple[SessionRow, str, str]:
    raw_token = generate_session_token()
    csrf_token = generate_csrf_token()
    now = utc_now()
    session = SessionRow(
        id=hash_session_token(raw_token),
        user_id=user.id,
        csrf_token=csrf_token,
        created_at=to_iso(now),
        last_seen_at=to_iso(now),
        expires_at=_expires_at(session_days),
    )
    db.add(session)
    await db.commit()
    return session, raw_token, csrf_token


async def authenticate_token(
    db: AsyncSession, raw_token: str
) -> tuple[User, SessionRow] | None:
    session_id = hash_session_token(raw_token)
    session = await db.get(SessionRow, session_id)
    if session is None:
        return None

    now = utc_now()
    if parse_iso(session.expires_at) <= now:
        await db.delete(session)
        await db.commit()
        return None

    last_seen = parse_iso(session.last_seen_at)
    if now - last_seen > IDLE_TIMEOUT:
        await db.delete(session)
        await db.commit()
        return None

    if now - last_seen > LAST_SEEN_REFRESH:
        session.last_seen_at = to_iso(now)
        try:
            await db.commit()
        except OperationalError:
            # last_seen_at is best-effort telemetry. A concurrent long writer
            # (for example a slow preflight) must not turn authentication, or
            # the rest of the request, into a 500.
            await db.rollback()
            session = await db.get(SessionRow, session_id)
            if session is None:
                return None
            logger.warning(
                "session last_seen_at update skipped",
                extra={"event": "auth.session.touch"},
            )

    user = await db.get(User, session.user_id)
    if user is None:
        await db.delete(session)
        await db.commit()
        return None
    return user, session


def verify_login(user: User, password: str) -> bool:
    return verify_password(user.password_hash, password)


async def delete_session(db: AsyncSession, session_id: str) -> None:
    session = await db.get(SessionRow, session_id)
    if session is not None:
        await db.delete(session)
        await db.commit()
