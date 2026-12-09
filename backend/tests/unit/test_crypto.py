import os
from pathlib import Path

from app.core.crypto import (
    SecretCipher,
    generate_csrf_token,
    generate_session_token,
    hash_password,
    hash_session_token,
    load_or_create_secret_key,
    mask_secret,
    verify_password,
)


def test_password_hash_roundtrip() -> None:
    hashed = hash_password("correct horse battery staple")

    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, "correct horse battery staple") is True


def test_password_hash_uses_salt() -> None:
    first = hash_password("same-password")
    second = hash_password("same-password")

    assert first != second


def test_wrong_password_is_rejected() -> None:
    hashed = hash_password("right")

    assert verify_password(hashed, "wrong") is False


def test_invalid_hash_is_rejected() -> None:
    assert verify_password("not-a-hash", "anything") is False


def test_cipher_roundtrip_and_mask() -> None:
    cipher = SecretCipher("test-secret")

    encrypted = cipher.encrypt("my-api-key-7f2a")

    assert encrypted != "my-api-key-7f2a"
    assert cipher.decrypt(encrypted) == "my-api-key-7f2a"
    assert mask_secret("my-api-key-7f2a") == "••••7f2a"
    assert mask_secret("") is None


def test_ciphertexts_differ() -> None:
    cipher = SecretCipher("test-secret")

    assert cipher.encrypt("same") != cipher.encrypt("same")


def test_load_or_create_secret_key(tmp_path: Path) -> None:
    key_path = tmp_path / "secret.key"

    first = load_or_create_secret_key(tmp_path, None)
    second = load_or_create_secret_key(tmp_path, None)

    assert first == second
    assert key_path.exists()
    if os.name == "posix":
        assert key_path.stat().st_mode & 0o777 == 0o600


def test_configured_secret_key_wins(tmp_path: Path) -> None:
    configured = "configured-secret-value"

    assert load_or_create_secret_key(tmp_path, configured) == configured
    assert not (tmp_path / "secret.key").exists()


def test_session_token_is_hashed_not_stored() -> None:
    token = generate_session_token()

    hashed = hash_session_token(token)

    assert len(hashed) == 64
    assert token not in hashed
    assert hash_session_token(token) == hashed


def test_tokens_are_unique() -> None:
    assert len({generate_session_token() for _ in range(50)}) == 50
    assert len({generate_csrf_token() for _ in range(50)}) == 50


def test_csrf_token_has_prefix() -> None:
    assert generate_csrf_token().startswith("csrf_")
