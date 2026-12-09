import io
import json
import logging

from app.core.logging import JsonFormatter, configure_logging, redact


def test_redact_masks_sensitive_keys_recursively() -> None:
    payload = {
        "token": "abc",
        "nested": {"api_key": "k", "ok": 1},
        "headers": {"Authorization": "Bearer x", "Accept": "json"},
        "items": [{"password": "p"}],
    }

    redacted = redact(payload)

    assert redacted["token"] == "***"
    assert redacted["nested"]["api_key"] == "***"
    assert redacted["nested"]["ok"] == 1
    assert redacted["headers"]["Authorization"] == "***"
    assert redacted["headers"]["Accept"] == "json"
    assert redacted["items"][0]["password"] == "***"


def test_formatter_emits_json_with_extra_fields() -> None:
    record = logging.LogRecord(
        name="app.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="listed directory",
        args=(),
        exc_info=None,
    )
    record.event = "scan.directory"
    record.run_id = "run_01J"
    record.path = "/TV/繁花"
    record.token = "secret"

    payload = json.loads(JsonFormatter().format(record))

    assert payload["level"] == "info"
    assert payload["event"] == "scan.directory"
    assert payload["message"] == "listed directory"
    assert payload["run_id"] == "run_01J"
    assert payload["path"] == "/TV/繁花"
    assert payload["token"] == "***"
    assert payload["ts"].endswith("Z")


def test_configure_logging_writes_json_lines() -> None:
    stream = io.StringIO()

    configure_logging("DEBUG", stream=stream)
    logging.getLogger("app.test").debug("hello", extra={"event": "test.event"})

    payload = json.loads(stream.getvalue().strip())
    assert payload["message"] == "hello"
    assert payload["event"] == "test.event"
    assert payload["level"] == "debug"


def test_configure_logging_replaces_handlers() -> None:
    configure_logging("INFO", stream=io.StringIO())
    configure_logging("INFO", stream=io.StringIO())

    assert len(logging.getLogger().handlers) == 1
