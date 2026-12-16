"""Resolve target contexts to endpoint adapters, entries and capabilities."""

from __future__ import annotations

import asyncio

from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import (
    EndpointCapabilities,
    MediaEndpoint,
    build_endpoint_path,
    close_adapter,
)
from app.core.errors import ValidationError
from app.core.paths import normalize_logical_path
from app.db.models import Endpoint
from app.domain.target import TargetContext
from app.services.endpoint_service import build_adapter


class EndpointResolver:
    """Resolve target endpoint contexts, caching adapters and capabilities.

    The library's own endpoint uses the already-constructed default adapter;
    mirror/STRM endpoints are loaded from the database once and their adapter
    is owned (and closed) by this resolver.
    """

    def __init__(
        self,
        db: AsyncSession,
        default_endpoint: Endpoint,
        default_adapter: MediaEndpoint,
    ) -> None:
        self._db = db
        self._default_endpoint = default_endpoint
        self._default_adapter = default_adapter
        self._resolved: dict[
            str, tuple[MediaEndpoint, Endpoint, EndpointCapabilities]
        ] = {}
        self._endpoints: dict[str, Endpoint] = {
            default_endpoint.id: default_endpoint
        }
        self._owned: list[tuple[str, MediaEndpoint]] = []
        self._lock = asyncio.Lock()

    async def resolve(
        self, context: TargetContext
    ) -> tuple[MediaEndpoint, Endpoint, EndpointCapabilities]:
        endpoint_id = context.endpoint_id
        cached = self._resolved.get(endpoint_id)
        if cached is not None:
            return cached
        async with self._lock:
            cached = self._resolved.get(endpoint_id)
            if cached is not None:
                return cached
            if endpoint_id == self._default_endpoint.id:
                endpoint = self._default_endpoint
                adapter = self._default_adapter
                owned = False
            else:
                endpoint_row = await self._db.get(Endpoint, endpoint_id)
                if endpoint_row is None or not endpoint_row.enabled:
                    raise ValidationError(f"目标端点不存在或已禁用: {endpoint_id}")
                endpoint = endpoint_row
                adapter = build_adapter(endpoint)
                owned = True
            try:
                capabilities = await adapter.capabilities(refresh=False)
            except BaseException:
                if owned:
                    await close_adapter(adapter)
                raise
            if owned:
                self._owned.append((endpoint_id, adapter))
            self._endpoints[endpoint.id] = endpoint
            entry = (adapter, endpoint, capabilities)
            self._resolved[endpoint_id] = entry
            return entry

    def adapter_path(self, context: TargetContext, logical_path: str) -> str:
        endpoint = self._endpoints.get(context.endpoint_id)
        if endpoint is None:
            raise ValidationError(f"目标端点尚未解析: {context.endpoint_id}")
        return build_endpoint_path(endpoint.root_path, context.root_path, logical_path)

    def context_for(self, endpoint: Endpoint, root_path: str) -> TargetContext:
        return TargetContext(endpoint.id, normalize_logical_path(root_path))

    async def close(self) -> None:
        owned = self._owned
        self._owned = []
        for endpoint_id, adapter in owned:
            self._resolved.pop(endpoint_id, None)
            self._endpoints.pop(endpoint_id, None)
            await close_adapter(adapter)
