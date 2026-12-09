"""Endpoint CRUD helpers, adapter construction and capability probing."""

import time
from dataclasses import asdict

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import EndpointCapabilities, MediaEndpoint
from app.adapters.local import LocalEndpoint
from app.core.errors import AppError, EndpointError, ErrorCode
from app.core.time import utc_now_iso
from app.db.models import Endpoint


def build_adapter(endpoint: Endpoint) -> MediaEndpoint:
    if endpoint.kind == "local":
        if not endpoint.base_url:
            raise EndpointError(message="本地端点缺少 base_url")
        return LocalEndpoint(endpoint.id, endpoint.base_url, endpoint.root_path)
    raise AppError(
        code=ErrorCode.ENDPOINT_UNSUPPORTED,
        message="OpenList 适配器将在 M3 提供",
    )


async def probe(endpoint: Endpoint) -> tuple[EndpointCapabilities, int]:
    started = time.perf_counter()
    capabilities = await build_adapter(endpoint).capabilities(refresh=True)
    latency_ms = int((time.perf_counter() - started) * 1000)
    return capabilities, latency_ms


def store_capabilities(endpoint: Endpoint, capabilities: EndpointCapabilities) -> None:
    endpoint.capabilities_json = asdict(capabilities)
    endpoint.capabilities_checked_at = utc_now_iso()


async def test_endpoint(
    db: AsyncSession, endpoint: Endpoint
) -> tuple[bool, int | None, EndpointCapabilities | None, str | None]:
    try:
        capabilities, latency_ms = await probe(endpoint)
    except AppError as exc:
        return False, None, None, exc.message
    except OSError as exc:
        return False, None, None, str(exc)

    store_capabilities(endpoint, capabilities)
    await db.commit()
    return True, latency_ms, capabilities, None
