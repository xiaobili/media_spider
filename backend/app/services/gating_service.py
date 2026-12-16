"""Confidence gating classification for change operations (M5).

Pure functions: planner drafts in, gate labels out. The caller persists the
label on ``change_ops.payload_json["gate"]`` and counts ``stats.auto/review``.
"""

from collections.abc import Sequence

from app.domain.enums import OpKind, OpStatus
from app.pipeline.planning.models import OperationDraft

GATE_AUTO = "auto"
GATE_REVIEW = "review"
GATE_SUSPECT = "suspect"

# Only well-matched items may be auto-applied; lower states need a human.
AUTO_ELIGIBLE_STATUSES = frozenset({"matched", "planned", "applied"})

_INFRA = "infra"


def classify(
    *,
    confidence: int | None,
    gate_status: str | None,
    hard_rule_blocked: bool,
    auto_threshold: int,
    review_threshold: int,
) -> str:
    if (
        hard_rule_blocked
        or confidence is None
        or gate_status not in AUTO_ELIGIBLE_STATUSES
    ):
        return GATE_REVIEW
    if confidence >= auto_threshold:
        return GATE_AUTO
    if confidence >= review_threshold:
        return GATE_REVIEW
    return GATE_SUSPECT


def assign_gates(
    operations: Sequence[OperationDraft],
    *,
    apply_policy: str,
    auto_threshold: int,
    review_threshold: int,
) -> list[str | None]:
    """Return one gate per operation; non-pending ops have no gate."""
    if apply_policy != "auto":
        return [
            GATE_REVIEW if op.status == OpStatus.PENDING.value else None
            for op in operations
        ]

    raw: list[str | None] = []
    for op in operations:
        if op.status != OpStatus.PENDING.value:
            raw.append(None)
        elif op.kind == OpKind.MKDIR.value:
            raw.append(_INFRA)
        else:
            payload = op.payload or {}
            raw.append(
                classify(
                    confidence=op.confidence,
                    gate_status=payload.get("gate_status"),
                    hard_rule_blocked=bool(payload.get("gate_hard_rule")),
                    auto_threshold=auto_threshold,
                    review_threshold=review_threshold,
                )
            )

    has_auto = GATE_AUTO in raw
    return [
        GATE_AUTO if gate == _INFRA and has_auto else GATE_REVIEW if gate == _INFRA else gate
        for gate in raw
    ]
