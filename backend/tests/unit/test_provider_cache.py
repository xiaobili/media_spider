from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from app.db.session import Database
from app.domain.enums import ProviderCacheKind
from app.providers.cache import ProviderCache, query_hash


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
    async with database.session_factory() as db:
        cache = ProviderCache(db)
        await cache.put(
            "tmdb",
            ProviderCacheKind.SEARCH_TV,
            {"titles": ["繁花"], "year": 2023},
            {"results": [1]},
        )
        await db.commit()

        value = await cache.get(
            "tmdb",
            ProviderCacheKind.SEARCH_TV,
            {"year": 2023, "titles": ["繁花"]},
        )

    assert value == {"results": [1]}


async def test_cache_is_scoped_by_provider_and_kind(database: Database) -> None:
    async with database.session_factory() as db:
        cache = ProviderCache(db)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
        await db.commit()

        assert await cache.get("bangumi", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
        assert await cache.get("tmdb", ProviderCacheKind.DETAIL_TV, {"q": 1}) is None


async def test_expired_entry_is_ignored(database: Database) -> None:
    clock = Clock()
    async with database.session_factory() as db:
        cache = ProviderCache(db, ttl_seconds=60, now=clock)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
        await db.commit()

        assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 1}

        clock.advance(seconds=61)
        assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None


async def test_put_refreshes_existing_row(database: Database) -> None:
    clock = Clock()
    async with database.session_factory() as db:
        cache = ProviderCache(db, ttl_seconds=60, now=clock)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
        await db.commit()
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 2})
        await db.commit()

    async with database.session_factory() as db:
        cache = ProviderCache(db, ttl_seconds=60, now=clock)
        assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 2}


async def test_force_refresh_bypasses_cached_entries(database: Database) -> None:
    async with database.session_factory() as db:
        cache = ProviderCache(db)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
        await db.commit()

        forced = ProviderCache(db, force_refresh=True)
        assert await forced.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
        assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) == {"x": 1}


async def test_invalidate(database: Database) -> None:
    async with database.session_factory() as db:
        cache = ProviderCache(db)
        await cache.put("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}, {"x": 1})
        await cache.put("bangumi", ProviderCacheKind.SEARCH_ANIME, {"q": 1}, {"y": 1})
        await db.commit()

        await cache.invalidate("tmdb")
        await db.commit()

        assert await cache.get("tmdb", ProviderCacheKind.SEARCH_TV, {"q": 1}) is None
        assert await cache.get("bangumi", ProviderCacheKind.SEARCH_ANIME, {"q": 1}) == {
            "y": 1
        }
