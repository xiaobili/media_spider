from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.db.models import ProviderCache as ProviderCacheRow
from app.db.session import Database
from app.domain.enums import ProviderCacheKind
from app.providers.cache import ProviderCache, query_hash
from sqlalchemy import select


class Clock:
    def __init__(self) -> None:
        self.current = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.current

    def advance(self, **kwargs: float) -> None:
        self.current += timedelta(**kwargs)


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'cache.db'}")
    await database.create_all()
    yield database
    await database.dispose()


def test_query_hash_is_order_insensitive() -> None:
    assert query_hash({"b": 1, "a": 2}) == query_hash({"a": 2, "b": 1})


async def test_put_and_get(database: Database) -> None:
    cache = ProviderCache(database)
    await cache.put(
        "tmdb",
        ProviderCacheKind.SEARCH_TV,
        {"titles": ["繁花"], "year": 2023},
        {"results": [1]},
    )

    value = await cache.get(
        "tmdb",
        ProviderCacheKind.SEARCH_TV,
        {"year": 2023, "titles": ["繁花"]},
    )

    assert value == {"results": [1]}


async def test_cache_is_scoped_by_provider_and_kind(database: Database) -> None:
    cache = ProviderCache(database)
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})

    assert await cache.get("bangumi", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
    assert await cache.get("tmdb", ProviderCacheKind.DETAIL_TV, {"q": 1}) is None


async def test_expired_entry_is_ignored(database: Database) -> None:
    clock = Clock()
    cache = ProviderCache(database, ttl_seconds=60, now=clock)
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})

    assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 1}

    clock.advance(seconds=61)
    assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None


async def test_put_refreshes_existing_row(database: Database) -> None:
    clock = Clock()
    cache = ProviderCache(database, ttl_seconds=60, now=clock)
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 2})

    assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 2}


async def test_force_refresh_bypasses_cached_entries(database: Database) -> None:
    cache = ProviderCache(database)
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})

    forced = ProviderCache(database, force_refresh=True)
    assert await forced.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
    assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 1}


async def test_invalidate(database: Database) -> None:
    cache = ProviderCache(database)
    await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
    await cache.put("bangumi", ProviderCacheKind.SEARCH_ANIME, {"q": 1}, {"y": 1})

    await cache.invalidate("tmdb")

    assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
    assert await cache.get("bangumi", ProviderCacheKind.SEARCH_ANIME, {"q": 1}) == {
        "y": 1
    }


async def test_put_commits_without_callers_transaction(database: Database) -> None:
    # A run session may stay open for a long time (network calls). Cache rows
    # must be committed independently so they never pin SQLite's writer lock.
    async with database.session_factory():
        cache = ProviderCache(database)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})

        async with database.session_factory() as probe:
            row = await probe.scalar(select(ProviderCacheRow))
        assert row is not None
