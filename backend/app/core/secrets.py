"""Process-level secret holder for adapter credential decryption.

MediaSpider is single-user / single-process, so the application secret is set
once during startup and reused by services that need to build encrypted-
credential adapters. Tests and CLI must set it explicitly.
"""

_secret_key: str | None = None


def set_secret_key(value: str | None) -> None:
    global _secret_key
    _secret_key = value


def get_secret_key() -> str | None:
    return _secret_key
