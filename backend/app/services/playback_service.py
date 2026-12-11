"""Signed playback tokens and playback URL resolution (M4 Task 4).

STRM files written with the ``resolver`` strategy hold a fixed URL
``/api/stream/{token}``. The token is Fernet-encrypted JSON carrying only the
endpoint id, the endpoint-relative logical path and an expiry timestamp — no
credentials. At playback time the service resolves the current provider URL
(OpenList ``raw_url``) and redirects to it, so signed URLs never go stale in
the STRM file itself.
"""

import json
import time
from dataclasses import dataclass

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import close_adapter
from app.core.crypto import SecretCipher
from app.core.errors import AppError, ErrorCode, NotFoundError
from app.core.secrets import get_secret_key
from app.db.models import Endpoint
from app.services.endpoint_service import build_adapter

DEFAULT_TOKEN_TTL_SECONDS = 365 * 24 * 60 * 60
_TOKEN_VERSION = 1
# Domain-separate playback tokens from stored-credential encryption.
_CIPHER_PREFIX = "playback-token:"


@dataclass(frozen=True, slots=True)
class PlaybackClaims:
    endpoint_id: str
    logical_path: str
    expires_at: int


def _cipher(secret: str | None) -> SecretCipher:
    resolved = secret if secret is not None else get_secret_key()
    if not resolved:
        raise AppError(code=ErrorCode.SECRET_KEY_MISSING)
    return SecretCipher(_CIPHER_PREFIX + resolved)


def create_token(
    endpoint_id: str,
    logical_path: str,
    ttl_seconds: int = DEFAULT_TOKEN_TTL_SECONDS,
    *,
    secret: str | None = None,
    now: int | None = None,
) -> str:
    issued = int(time.time()) if now is None else now
    payload = {
        "v": _TOKEN_VERSION,
        "endpoint_id": endpoint_id,
        "logical_path": logical_path,
        "expires_at": issued + ttl_seconds,
    }
    return _cipher(secret).encrypt(json.dumps(payload, separators=(",", ":")))


def verify_token(
    token: str, *, secret: str | None = None, now: int | None = None
) -> PlaybackClaims:
    try:
        raw = _cipher(secret).decrypt(token)
        payload = json.loads(raw)
    except (ValueError, InvalidToken, json.JSONDecodeError):
        raise AppError(code=ErrorCode.PLAYBACK_TOKEN_INVALID) from None

    if not isinstance(payload, dict):
        raise AppError(code=ErrorCode.PLAYBACK_TOKEN_INVALID)
    endpoint_id = payload.get("endpoint_id")
    logical_path = payload.get("logical_path")
    expires_at = payload.get("expires_at")
    if (
        payload.get("v") != _TOKEN_VERSION
        or not isinstance(endpoint_id, str)
        or not endpoint_id
        or not isinstance(logical_path, str)
        or not logical_path
        or not isinstance(expires_at, int)
    ):
        raise AppError(code=ErrorCode.PLAYBACK_TOKEN_INVALID)

    current = int(time.time()) if now is None else now
    if expires_at <= current:
        raise AppError(code=ErrorCode.PLAYBACK_TOKEN_EXPIRED)

    return PlaybackClaims(
        endpoint_id=endpoint_id, logical_path=logical_path, expires_at=expires_at
    )


async def resolve_playback_url(
    db: AsyncSession,
    endpoint_id: str,
    logical_path: str,
    *,
    prefer_direct: bool = False,
) -> str:
    """Resolve the current playback URL through the endpoint adapter.

    ``prefer_direct`` asks adapters that distinguish proxy and direct links to
    return the direct download URL (OpenList ``/d/``) instead of a web-proxy
    ``/p/`` URL. The signed resolver endpoint keeps the default behaviour.
    """
    endpoint = await db.get(Endpoint, endpoint_id)
    if endpoint is None or not endpoint.enabled:
        raise NotFoundError("播放端点不存在或已禁用")

    adapter = build_adapter(endpoint)
    try:
        direct_resolver = getattr(adapter, "direct_playback_url", None)
        if prefer_direct and direct_resolver is not None:
            url = await direct_resolver(logical_path)
        else:
            url = await adapter.playback_url(logical_path)
    finally:
        await close_adapter(adapter)
    if not url:
        raise NotFoundError("该端点不提供播放地址")
    return url
