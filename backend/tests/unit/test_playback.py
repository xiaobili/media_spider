"""Unit tests for playback token signing and verification (M4 Task 4)."""

import time

import pytest
from app.core.errors import AppError, ErrorCode
from app.core.secrets import set_secret_key
from app.services import playback_service


@pytest.fixture(autouse=True)
def _secret() -> None:
    set_secret_key("playback-test-secret")
    yield
    set_secret_key(None)


def test_token_roundtrip_preserves_claims() -> None:
    token = playback_service.create_token("ep_1", "/Movies/A (2020)/A.mkv", ttl_seconds=60)

    claims = playback_service.verify_token(token)

    assert claims.endpoint_id == "ep_1"
    assert claims.logical_path == "/Movies/A (2020)/A.mkv"
    assert claims.expires_at > int(time.time())


def test_tampered_token_is_rejected() -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv")
    tampered = token[:-1] + ("A" if token[-1] != "A" else "B")

    with pytest.raises(AppError) as excinfo:
        playback_service.verify_token(tampered)

    assert excinfo.value.code is ErrorCode.PLAYBACK_TOKEN_INVALID
    assert excinfo.value.http_status == 400


def test_malformed_token_is_rejected() -> None:
    with pytest.raises(AppError) as excinfo:
        playback_service.verify_token("not-a-token")

    assert excinfo.value.code is ErrorCode.PLAYBACK_TOKEN_INVALID


def test_expired_token_reports_gone() -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv", ttl_seconds=-1)

    with pytest.raises(AppError) as excinfo:
        playback_service.verify_token(token)

    assert excinfo.value.code is ErrorCode.PLAYBACK_TOKEN_EXPIRED
    assert excinfo.value.http_status == 410


def test_token_requires_process_secret() -> None:
    set_secret_key(None)

    with pytest.raises(AppError) as excinfo:
        playback_service.create_token("ep_1", "/Movies/A.mkv")

    assert excinfo.value.code is ErrorCode.SECRET_KEY_MISSING


def test_token_signed_with_other_secret_is_rejected() -> None:
    token = playback_service.create_token("ep_1", "/Movies/A.mkv")
    set_secret_key("another-secret")

    with pytest.raises(AppError) as excinfo:
        playback_service.verify_token(token)

    assert excinfo.value.code is ErrorCode.PLAYBACK_TOKEN_INVALID


def test_expiry_boundary_is_exclusive() -> None:
    token = playback_service.create_token(
        "ep_1", "/Movies/A.mkv", ttl_seconds=10, now=1_000
    )

    claims = playback_service.verify_token(token, now=1_009)
    assert claims.expires_at == 1_010

    with pytest.raises(AppError) as excinfo:
        playback_service.verify_token(token, now=1_010)
    assert excinfo.value.code is ErrorCode.PLAYBACK_TOKEN_EXPIRED


def test_default_ttl_covers_a_year() -> None:
    assert playback_service.DEFAULT_TOKEN_TTL_SECONDS >= 365 * 24 * 60 * 60
