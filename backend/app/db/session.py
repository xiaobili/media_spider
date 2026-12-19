"""Async engine / session factory with SQLite PRAGMAs."""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import Engine, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.db import models  # noqa: F401  (register mappers)
from app.db.base import Base

# Design policy: retry SQLITE_BUSY with exponential backoff up to ~3.6s of
# sleeps (each attempt can additionally wait inside ``busy_timeout``).
# ``busy_timeout`` waits for the lock, but SQLite skips the busy handler in a
# few cases (for example, promoting a read transaction to a write one when
# another connection committed) and a long writer in another task can outlive
# the timeout. Retried units must open a fresh transaction and be idempotent.
BUSY_RETRY_DELAYS: tuple[float, ...] = (0.05, 0.15, 0.4, 1.0, 2.0)


def is_sqlite_busy(exc: BaseException) -> bool:
    if not isinstance(exc, OperationalError):
        return False
    origin = str(exc.orig if exc.orig is not None else exc).lower()
    return "database is locked" in origin or "database table is locked" in origin


async def retry_on_sqlite_busy[T](
    action: Callable[[], Awaitable[T]],
    *,
    lock: asyncio.Lock | None = None,
) -> T:
    """Run one short DB unit again when SQLite reports its single writer busy.

    ``lock`` serializes in-process write units. Without it concurrent writers
    wait inside SQLite's busy handler, which expires if the holding task cannot
    resume on the event loop in time (for example during a slow synchronous
    call) and surfaces as ``database is locked``. Waiting on an asyncio lock is
    cooperative, so the loser only touches SQLite after the winner commits.
    """
    attempts = len(BUSY_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        if attempt:
            await asyncio.sleep(BUSY_RETRY_DELAYS[attempt - 1])
        try:
            if lock is None:
                return await action()
            async with lock:
                return await action()
        except OperationalError as exc:
            if attempt == attempts - 1 or not is_sqlite_busy(exc):
                raise
    raise AssertionError("unreachable")


def install_sqlite_pragmas(sync_engine: Engine, busy_timeout_ms: int) -> None:
    @event.listens_for(sync_engine, "connect")
    def _set_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode = WAL")
        cursor.execute("PRAGMA foreign_keys = ON")
        cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        cursor.execute("PRAGMA synchronous = NORMAL")
        cursor.execute("PRAGMA temp_store = MEMORY")
        cursor.close()


class Database:
    def __init__(self, url: str, busy_timeout_ms: int = 5000) -> None:
        self.engine: AsyncEngine = create_async_engine(
            url,
            connect_args={"timeout": busy_timeout_ms / 1000},
        )
        install_sqlite_pragmas(self.engine.sync_engine, busy_timeout_ms)
        self.session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
            self.engine, expire_on_commit=False
        )
        self._write_lock = asyncio.Lock()

    async def run_write[T](self, action: Callable[[], Awaitable[T]]) -> T:
        """Run one short write transaction, serialized within this process."""
        return await retry_on_sqlite_busy(action, lock=self._write_lock)

    async def create_all(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)

    async def drop_all(self) -> None:
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.drop_all)

    async def dispose(self) -> None:
        await self.engine.dispose()
