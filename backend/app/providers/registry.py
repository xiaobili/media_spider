"""Build concrete providers from stored provider configuration."""

import json

from sqlalchemy import select

from app.core.crypto import SecretCipher
from app.db.models import ProviderConfig
from app.db.session import Database
from app.providers.bangumi import BangumiProvider
from app.providers.base import PROVIDER_LIMITS, ScrapeProvider
from app.providers.cache import ProviderCache
from app.providers.limiter import CircuitBreaker, ProviderRateLimiter
from app.providers.tmdb import TMDBProvider


async def build_providers(
    database: Database,
    cipher: SecretCipher,
    *,
    force_refresh: bool = False,
) -> dict[str, ScrapeProvider]:
    providers: dict[str, ScrapeProvider] = {}
    async with database.session_factory() as db:
        rows = (
            await db.scalars(
                select(ProviderConfig).where(ProviderConfig.enabled.is_(True))
            )
        ).all()
    cache = ProviderCache(database, force_refresh=force_refresh)

    for row in rows:
        credentials: dict[str, str] = {}
        if row.credentials_enc:
            try:
                credentials = json.loads(cipher.decrypt(row.credentials_enc))
            except (ValueError, json.JSONDecodeError):
                credentials = {}

        limits = PROVIDER_LIMITS.get(row.provider, (4, 0.0))
        limiter = ProviderRateLimiter(*limits)
        breaker = CircuitBreaker()

        if row.provider == "tmdb":
            api_key = credentials.get("api_key")
            access_token = credentials.get("access_token")
            if not api_key and not access_token:
                continue
            providers["tmdb"] = TMDBProvider(
                api_key,
                access_token=access_token,
                cache=cache,
                limiter=limiter,
                breaker=breaker,
            )
        elif row.provider == "bangumi":
            providers["bangumi"] = BangumiProvider(
                credentials.get("token"),
                cache=cache,
                limiter=limiter,
                breaker=breaker,
            )
    return providers


async def close_providers(providers: dict[str, ScrapeProvider]) -> None:
    for provider in providers.values():
        close = getattr(provider, "aclose", None)
        if close is not None:
            await close()
