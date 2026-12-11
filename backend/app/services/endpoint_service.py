"""Endpoint CRUD helpers, adapter construction and capability probing."""

import json
import math
import time
from dataclasses import asdict
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import EndpointCapabilities, MediaEndpoint, close_adapter
from app.adapters.local import LocalEndpoint
from app.adapters.openlist import (
    DEFAULT_CONSISTENCY_TIMEOUT,
    DEFAULT_POLL_INTERVAL,
    OpenListEndpoint,
)
from app.core.crypto import SecretCipher
from app.core.errors import AppError, EndpointError, ErrorCode
from app.core.paths import normalize_logical_path
from app.core.secrets import get_secret_key
from app.core.time import utc_now_iso
from app.db.models import Endpoint


def _positive_float(value: Any, default: float, *, maximum: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number) or number <= 0 or number > maximum:
        return default
    return number


def build_adapter(
    endpoint: Endpoint, *, root_path: str | None = None
) -> MediaEndpoint:
    """Build an adapter for an endpoint.

    ``root_path`` overrides the endpoint's own root. The path picker uses ``/``
    so it can browse the whole storage while choosing a new root.
    """
    resolved_root = (
        normalize_logical_path(root_path) if root_path is not None else endpoint.root_path
    )
    if endpoint.kind == "local":
        if not endpoint.base_url:
            raise EndpointError(message="本地端点缺少 base_url")
        return LocalEndpoint(endpoint.id, endpoint.base_url, resolved_root)
    if endpoint.kind == "openlist":
        if not endpoint.base_url:
            raise EndpointError("OpenList 端点缺少 base_url")
        credentials: dict[str, Any] = {}
        if endpoint.credentials_enc:
            secret = get_secret_key()
            if not secret:
                raise AppError(code=ErrorCode.SECRET_KEY_MISSING)
            try:
                credentials = json.loads(
                    SecretCipher(secret).decrypt(endpoint.credentials_enc)
                )
            except (ValueError, json.JSONDecodeError) as exc:
                raise EndpointError(
                    "OpenList 凭据无法解密",
                    code=ErrorCode.ENDPOINT_AUTH_FAILED,
                ) from exc
        consistency = _positive_float(
            credentials.get("consistency_timeout"),
            DEFAULT_CONSISTENCY_TIMEOUT,
            maximum=300.0,
        )
        poll_interval = _positive_float(
            credentials.get("poll_interval"),
            DEFAULT_POLL_INTERVAL,
            maximum=10.0,
        )
        return OpenListEndpoint(
            endpoint.id,
            endpoint.base_url,
            resolved_root,
            token=credentials.get("token") if isinstance(credentials.get("token"), str) else None,
            username=credentials.get("username")
            if isinstance(credentials.get("username"), str)
            else None,
            password=credentials.get("password")
            if isinstance(credentials.get("password"), str)
            else None,
            consistency_timeout=consistency,
            poll_interval=poll_interval,
        )
    raise AppError(
        code=ErrorCode.ENDPOINT_UNSUPPORTED,
        message=f"不支持的端点类型: {endpoint.kind}",
    )


async def probe(endpoint: Endpoint) -> tuple[EndpointCapabilities, int]:
    started = time.perf_counter()
    adapter = build_adapter(endpoint)
    try:
        capabilities = await adapter.capabilities(refresh=True)
    finally:
        await close_adapter(adapter)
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
