"""DB-backed provider response cache with TTL."""

import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.core.time import parse_iso, to_iso, utc_now
from app.db.models import ProviderCache as ProviderCacheRow
from app.domain.enums import ProviderCacheKind

DEFAULT_TTL_SECONDS = 7 * 24 * 3600


def query_hash(query: Any) -> str:
    canonical = json.dumps(query, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class ProviderCache:
    def __init__(
        self,
        db: AsyncSession,
        *,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
        now: Callable[[], datetime] | None = None,
        force_refresh: bool = False,
    ) -> None:
        self.db = db
        self.ttl_seconds = ttl_seconds
        self._now = now or utc_now
        self.force_refresh = force_refresh

    async def get(
        self, provider: str, cache_kind: ProviderCacheKind, query: Any
    ) -> Any | None:
        if self.force_refresh:
            return None
        digest = query_hash(query)
        row = await self.db.scalar(
            select(ProviderCacheRow).where(
                ProviderCacheRow.provider == provider,
                ProviderCacheRow.cache_kind == cache_kind.value,
                ProviderCacheRow.query_hash == digest,
            )
        )
        if row is None:
            return None
        if parse_iso(row.expires_at) <= self._now():
            return None
        return row.payload_json

    async def put(
        self,
        provider: str,
        cache_kind: ProviderCacheKind,
        query: Any,
        payload: Any,
    ) -> None:
        digest = query_hash(query)
        now = self._now()
        row = await self.db.scalar(
            select(ProviderCacheRow).where(
                ProviderCacheRow.provider == provider,
                ProviderCacheRow.cache_kind == cache_kind.value,
                ProviderCacheRow.query_hash == digest,
            )
        )
        expires_at = to_iso(now + timedelta(seconds=self.ttl_seconds))
        if row is None:
            row = ProviderCacheRow(
                id=new_id("pc_"),
                provider=provider,
                cache_kind=cache_kind.value,
                query_hash=digest,
                payload_json=payload,
                fetched_at=to_iso(now),
                expires_at=expires_at,
            )
            self.db.add(row)
        else:
            row.payload_json = payload
            row.fetched_at = to_iso(now)
            row.expires_at = expires_at
        await self.db.flush()

    async def invalidate(
        self, provider: str | None = None, cache_kind: ProviderCacheKind | None = None
    ) -> None:
        statement = select(ProviderCacheRow)
        if provider is not None:
            statement = statement.where(ProviderCacheRow.provider == provider)
        if cache_kind is not None:
            statement = statement.where(ProviderCacheRow.cache_kind == cache_kind.value)
        for row in (await self.db.scalars(statement)).all():
            await self.db.delete(row)
