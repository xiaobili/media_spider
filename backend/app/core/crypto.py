"""Password hashing, secret encryption, session and CSRF tokens."""

import base64
import hashlib
import secrets
from pathlib import Path

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken

_hasher = PasswordHasher(
    time_cost=2,
    memory_cost=19456,
    parallelism=1,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError, ValueError):
        return False


def _fernet_key(secret: str) -> bytes:
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


class SecretCipher:
    """Symmetric encryption for credentials stored in the database."""

    def __init__(self, secret: str) -> None:
        self._fernet = Fernet(_fernet_key(secret))

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken as exc:
            raise ValueError("invalid ciphertext") from exc


def mask_secret(secret: str | None) -> str | None:
    if not secret:
        return None
    return "••••" + secret[-4:]


def load_or_create_secret_key(data_dir: Path, configured: str | None) -> str:
    """Return the configured key or a persisted generated key (mode 0600)."""
    if configured:
        return configured

    data_dir.mkdir(parents=True, exist_ok=True)
    key_path = data_dir / "secret.key"
    if key_path.exists():
        return key_path.read_text(encoding="utf-8").strip()

    generated = Fernet.generate_key().decode("ascii")
    key_path.write_text(generated, encoding="utf-8")
    key_path.chmod(0o600)
    return generated


def generate_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_csrf_token() -> str:
    return f"csrf_{secrets.token_urlsafe(32)}"


def tokens_match(expected: str, provided: str) -> bool:
    return secrets.compare_digest(expected, provided)
