import time

import pytest
from app.core.ids import ID_PREFIXES, new_id, reset_ulid_state, ulid

ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"


@pytest.fixture(autouse=True)
def _fresh_ulid_state() -> None:
    reset_ulid_state()


def _decode(text: str) -> int:
    value = 0
    for char in text:
        value = value * 32 + ALPHABET.index(char)
    return value


def test_new_id_has_prefix_and_ulid_body() -> None:
    item_id = new_id("item_")

    prefix, _, body = item_id.partition("_")
    assert prefix == "item"
    assert len(body) == 26
    assert set(body) <= set(ALPHABET)


def test_all_design_prefixes_are_valid() -> None:
    for prefix in ID_PREFIXES.values():
        generated = new_id(prefix)

        assert generated.startswith(prefix)
        assert len(generated) == len(prefix) + 26


def test_unknown_prefix_is_rejected() -> None:
    with pytest.raises(ValueError):
        new_id("bogus_")


def test_ulid_encodes_timestamp() -> None:
    now_ms = 1_700_000_000_123

    generated = ulid(now_ms=now_ms)

    assert _decode(generated[:10]) == now_ms


def test_ulid_is_monotonic_within_same_millisecond() -> None:
    now_ms = 1_700_000_000_000

    values = [ulid(now_ms=now_ms) for _ in range(500)]

    assert values == sorted(values)
    assert len(set(values)) == len(values)


def test_ulid_does_not_go_backwards_on_clock_skew() -> None:
    first = ulid(now_ms=1_700_000_000_500)
    second = ulid(now_ms=1_700_000_000_100)

    assert second > first


def test_ulid_default_uses_wall_clock() -> None:
    before = int(time.time() * 1000)

    generated = ulid()

    after = int(time.time() * 1000)
    assert before <= _decode(generated[:10]) <= after
