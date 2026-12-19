import asyncio
from pathlib import Path

from app.db.session import Database
from sqlalchemy import text


async def test_run_write_serializes_waiting_writers(tmp_path: Path) -> None:
    """Concurrent in-process writers must queue on the event loop, not SQLite.

    A transaction that takes longer than ``busy_timeout`` to commit (for
    example because the event loop was briefly stalled) makes any other task
    waiting inside SQLite's busy handler fail with ``database is locked``.
    Serializing short write units in-process turns that into a cooperative
    wait: the second writer only touches SQLite after the first commits.
    """
    database = Database(
        f"sqlite+aiosqlite:///{tmp_path / 'serialized.db'}", busy_timeout_ms=20
    )
    await database.create_all()
    try:
        started = asyncio.Event()
        release = asyncio.Event()
        results: list[str] = []

        async def first() -> None:
            async def store() -> None:
                async with database.session_factory() as db:
                    await db.execute(text("UPDATE users SET username = username"))
                    started.set()
                    await release.wait()
                    await db.commit()
                    results.append("first")

            await database.run_write(store)

        async def second() -> None:
            async def store() -> None:
                async with database.session_factory() as db:
                    await db.execute(text("UPDATE users SET username = username"))
                    await db.commit()
                    results.append("second")

            await database.run_write(store)

        first_task = asyncio.create_task(first())
        await asyncio.wait_for(started.wait(), timeout=5)
        second_task = asyncio.create_task(second())
        await asyncio.sleep(0.15)
        assert results == []
        release.set()
        await asyncio.wait_for(asyncio.gather(first_task, second_task), timeout=5)
        assert results == ["first", "second"]
    finally:
        await database.dispose()
