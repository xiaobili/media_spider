"""Prefixed ULID identifiers.

Format: ``{prefix}_{ulid}`` where the ULID is 26 Crockford Base32 characters
(48-bit millisecond timestamp + 80-bit randomness). Generation is monotonic
even when several IDs are created within the same millisecond.
"""

import secrets
import threading
import time
from typing import Final

ALPHABET: Final = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_TIME_CHARS: Final = 10
_RANDOM_CHARS: Final = 16
_MAX_TIMESTAMP: Final = 1 << 48
_MAX_RANDOM: Final = (1 << 80) - 1

ID_PREFIXES: Final[dict[str, str]] = {
    "user": "usr_",
    "endpoint": "ep_",
    "library": "lib_",
    "naming_template": "tpl_",
    "provider_config": "prov_",
    "media_item": "item_",
    "media_file": "file_",
    "candidate": "cand_",
    "run": "run_",
    "run_log": "log_",
    "change_set": "cs_",
    "change_op": "op_",
    "override": "ovr_",
    "backup": "bak_",
    "provider_cache": "pc_",
    "request": "req_",
}
_VALID_PREFIXES: Final = frozenset(ID_PREFIXES.values())

_lock = threading.Lock()
_last_ms = -1
_last_random = 0


def _encode(value: int, length: int) -> str:
    chars = ["0"] * length
    for index in range(length - 1, -1, -1):
        chars[index] = ALPHABET[value & 0x1F]
        value >>= 5
    return "".join(chars)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def ulid(now_ms: int | None = None) -> str:
    """Return a monotonic ULID, optionally pinned to ``now_ms``."""
    global _last_ms, _last_random

    timestamp = _now_ms() if now_ms is None else now_ms
    if not 0 <= timestamp < _MAX_TIMESTAMP:
        raise ValueError("timestamp out of ULID range")

    with _lock:
        if timestamp < _last_ms:
            timestamp = _last_ms
        if timestamp == _last_ms:
            random_part = _last_random + 1
            if random_part > _MAX_RANDOM:
                timestamp = _last_ms + 1
                if timestamp >= _MAX_TIMESTAMP:
                    raise ValueError("ULID space exhausted")
                random_part = secrets.randbits(80)
        else:
            random_part = secrets.randbits(80)
        _last_ms = timestamp
        _last_random = random_part

    return _encode(timestamp, _TIME_CHARS) + _encode(random_part, _RANDOM_CHARS)


def new_id(prefix: str, now_ms: int | None = None) -> str:
    """Create a new prefixed identifier, e.g. ``run_01J...``."""
    if prefix not in _VALID_PREFIXES:
        raise ValueError(f"unknown id prefix: {prefix}")
    return f"{prefix}{ulid(now_ms=now_ms)}"


def reset_ulid_state() -> None:
    """Reset monotonic state. Intended for tests only."""
    global _last_ms, _last_random
    with _lock:
        _last_ms = -1
        _last_random = 0
