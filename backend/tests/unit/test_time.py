from datetime import UTC, datetime

from app.core.time import ms_to_iso, now_ms, parse_iso, to_iso, utc_now_iso


def test_utc_now_iso_format() -> None:
    value = utc_now_iso()

    assert value.endswith("Z")
    assert len(value) == len("2026-12-09T12:00:00.000Z")
    assert value[10] == "T"


def test_to_iso_normalizes_to_utc() -> None:
    moment = datetime(2026, 12, 9, 20, 0, tzinfo=UTC)

    assert to_iso(moment) == "2026-12-09T20:00:00.000Z"


def test_naive_datetime_is_treated_as_utc() -> None:
    assert to_iso(datetime(2026, 12, 9, 20, 0)) == "2026-12-09T20:00:00.000Z"


def test_parse_iso_roundtrip() -> None:
    value = "2026-12-09T20:00:00.123Z"

    parsed = parse_iso(value)

    assert parsed.tzinfo is not None
    assert to_iso(parsed) == value


def test_ms_to_iso() -> None:
    assert ms_to_iso(1_700_000_000_123) == "2023-11-14T22:13:20.123Z"


def test_now_ms_is_epoch_milliseconds() -> None:
    assert abs(now_ms() - int(datetime.now(tz=UTC).timestamp() * 1000)) < 5_000
