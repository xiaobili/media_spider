"""Shared FastAPI dependencies."""

from collections.abc import AsyncIterator
from dataclasses import dataclass

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.crypto import SecretCipher, tokens_match
from app.core.errors import AppError, ErrorCode, UnauthorizedError
from app.db.models import SessionRow, User
from app.db.session import Database
from app.services.auth_service import SESSION_COOKIE, authenticate_token


def get_settings(request: Request) -> Settings:
    settings: Settings = request.app.state.settings
    return settings


def get_database(request: Request) -> Database:
    database: Database = request.app.state.database
    return database


async def get_db_session(request: Request) -> AsyncIterator[AsyncSession]:
    database = get_database(request)
    async with database.session_factory() as session:
        yield session


def get_cipher(request: Request) -> SecretCipher:
    secret = getattr(request.app.state, "secret_key", None)
    if not secret:
        raise AppError(code=ErrorCode.SECRET_KEY_MISSING)
    return SecretCipher(secret)


@dataclass(frozen=True)
class AuthContext:
    user: User
    session: SessionRow
    csrf_token: str


async def require_user(
    request: Request, db: AsyncSession = Depends(get_db_session)
) -> AuthContext:
    raw_token = request.cookies.get(SESSION_COOKIE)
    if not raw_token:
        raise UnauthorizedError()
    authenticated = await authenticate_token(db, raw_token)
    if authenticated is None:
        raise UnauthorizedError()
    user, session = authenticated
    return AuthContext(user=user, session=session, csrf_token=session.csrf_token)


async def require_csrf(
    request: Request, context: AuthContext = Depends(require_user)
) -> AuthContext:
    provided = request.headers.get("X-CSRF-Token")
    if not provided or not tokens_match(context.csrf_token, provided):
        raise AppError(code=ErrorCode.CSRF_INVALID)
    return context
