from __future__ import annotations

from typing import Any

from app.pipeline.execution.status import (
    changeset_status_after_apply,
    changeset_status_after_undo,
)


def op(status: Any) -> Any:
    return type("Operation", (), {"status": status})()


def test_apply_and_undo_terminal_rules() -> None:
    assert changeset_status_after_apply([op("applied"), op("skipped")]) == "applied"
    assert (
        changeset_status_after_apply([op("applied"), op("failed")])
        == "partially_applied"
    )
    assert changeset_status_after_apply([op("failed")]) == "failed"
    assert (
        changeset_status_after_apply([op("applied"), op("pending")])
        == "partially_applied"
    )
    assert (
        changeset_status_after_apply([op("applied"), op("undone")])
        == "partially_applied"
    )
    assert changeset_status_after_apply([op("undone")]) == "undone"
    assert (
        changeset_status_after_undo([op("undone"), op("failed")])
        == "partially_applied"
    )
    assert changeset_status_after_undo([op("undone"), op("skipped")]) == "undone"


def test_apply_waits_for_running_and_empty_is_applied() -> None:
    assert changeset_status_after_apply([]) == "applied"
    assert changeset_status_after_apply([op("skipped")]) == "applied"
    assert (
        changeset_status_after_apply([op("applied"), op("running")])
        == "partially_applied"
    )
    assert changeset_status_after_apply([op("running")]) == "partially_applied"
    assert (
        changeset_status_after_apply([op("applied"), op("failed"), op("undone")])
        == "partially_applied"
    )
    assert (
        changeset_status_after_apply([op("failed"), op("undone")]) == "failed"
    )
    assert changeset_status_after_apply([op("applied")]) == "applied"


def test_undo_partial_and_complete_rules() -> None:
    assert changeset_status_after_undo([op("undone")]) == "undone"
    assert changeset_status_after_undo([op("skipped")]) == "undone"
    assert changeset_status_after_undo([]) == "undone"
    assert changeset_status_after_undo([op("undone"), op("applied")]) == "partially_applied"
    assert changeset_status_after_undo([op("applied")]) == "partially_applied"


def test_undo_with_waiting_operations_is_not_undone() -> None:
    assert (
        changeset_status_after_undo([op("undone"), op("pending")])
        == "partially_applied"
    )
    assert (
        changeset_status_after_undo([op("undone"), op("running")])
        == "partially_applied"
    )
    assert changeset_status_after_undo([op("pending")]) == "partially_applied"
    assert (
        changeset_status_after_undo([op("skipped"), op("pending")])
        == "partially_applied"
    )
    assert (
        changeset_status_after_undo([op("undone"), op("skipped")]) == "undone"
    )
