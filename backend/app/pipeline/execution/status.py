"""Changeset terminal status rules from operation status counts."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from app.domain.enums import ChangeSetStatus, OpStatus


def _status_value(operation: Any) -> str:
    raw = getattr(operation, "status", "")
    value = getattr(raw, "value", raw)
    return value if isinstance(value, str) else str(value)


def _count(operations: Sequence[Any], status: OpStatus) -> int:
    target = status.value
    return sum(1 for operation in operations if _status_value(operation) == target)


def changeset_status_after_apply(operations: Sequence[Any]) -> str:
    """Compute the terminal changeset status after an apply pass."""
    waiting = _count(operations, OpStatus.PENDING) + _count(operations, OpStatus.RUNNING)
    if waiting > 0:
        return ChangeSetStatus.PARTIALLY_APPLIED.value

    applied = _count(operations, OpStatus.APPLIED)
    failed = _count(operations, OpStatus.FAILED)
    if failed > 0:
        if applied > 0:
            return ChangeSetStatus.PARTIALLY_APPLIED.value
        return ChangeSetStatus.FAILED.value

    undone = _count(operations, OpStatus.UNDONE)
    if undone > 0:
        if applied > 0:
            return ChangeSetStatus.PARTIALLY_APPLIED.value
        return ChangeSetStatus.UNDONE.value

    return ChangeSetStatus.APPLIED.value


def changeset_status_after_undo(operations: Sequence[Any]) -> str:
    """Compute the terminal changeset status after an undo pass."""
    applied = _count(operations, OpStatus.APPLIED)
    failed = _count(operations, OpStatus.FAILED)
    waiting = _count(operations, OpStatus.PENDING) + _count(
        operations, OpStatus.RUNNING
    )
    if applied == 0 and failed == 0 and waiting == 0:
        return ChangeSetStatus.UNDONE.value
    return ChangeSetStatus.PARTIALLY_APPLIED.value
