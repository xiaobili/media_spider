"""Unit tests for the confidence gate classifier (M5 Task 1)."""

from app.pipeline.planner import OperationDraft
from app.services.gating_service import assign_gates, classify


def test_threshold_boundaries() -> None:
    def gate(confidence: int) -> str:
        return classify(
            confidence=confidence,
            gate_status="matched",
            hard_rule_blocked=False,
            auto_threshold=90,
            review_threshold=60,
        )

    assert gate(100) == "auto"
    assert gate(90) == "auto"
    assert gate(89) == "review"
    assert gate(60) == "review"
    assert gate(59) == "suspect"
    assert gate(0) == "suspect"


def test_none_confidence_and_hard_rules_never_auto() -> None:
    assert (
        classify(
            confidence=None,
            gate_status="matched",
            hard_rule_blocked=False,
            auto_threshold=90,
            review_threshold=60,
        )
        == "review"
    )
    assert (
        classify(
            confidence=100,
            gate_status="matched",
            hard_rule_blocked=True,
            auto_threshold=10,
            review_threshold=0,
        )
        == "review"
    )
    assert (
        classify(
            confidence=100,
            gate_status="needs_review",
            hard_rule_blocked=False,
            auto_threshold=10,
            review_threshold=0,
        )
        == "review"
    )
    assert (
        classify(
            confidence=100,
            gate_status=None,
            hard_rule_blocked=False,
            auto_threshold=10,
            review_threshold=0,
        )
        == "review"
    )


def _draft(
    kind: str = "move",
    confidence: int | None = 95,
    gate_status: str | None = "matched",
    status: str = "pending",
) -> OperationDraft:
    payload = {"gate_status": gate_status} if gate_status is not None else {}
    return OperationDraft(
        kind=kind,
        item_id="item_1",
        role=None,
        source_path="/a.mkv",
        target_path="/b.mkv",
        payload=payload,
        confidence=confidence,
        status=status,
    )


def test_mkdir_folds_into_auto_subset_when_user_ops_are_auto() -> None:
    ops = [_draft(kind="mkdir", confidence=None, gate_status=None), _draft()]

    gates = assign_gates(
        ops, apply_policy="auto", auto_threshold=90, review_threshold=60
    )

    assert gates == ["auto", "auto"]


def test_mkdir_is_review_without_auto_ops() -> None:
    ops = [
        _draft(kind="mkdir", confidence=None, gate_status=None),
        _draft(confidence=70),
    ]

    gates = assign_gates(
        ops, apply_policy="auto", auto_threshold=90, review_threshold=60
    )

    assert gates == ["review", "review"]


def test_review_all_never_auto_and_non_pending_has_no_gate() -> None:
    ops = [_draft(), _draft(confidence=95, status="skipped")]

    gates = assign_gates(
        ops, apply_policy="review_all", auto_threshold=90, review_threshold=60
    )

    assert gates == ["review", None]


def test_auto_policy_keeps_suspect_and_hard_rule_accounting() -> None:
    ops = [
        _draft(confidence=95),
        _draft(confidence=70),
        _draft(confidence=40),
        _draft(confidence=100, gate_status="needs_review"),
    ]

    gates = assign_gates(
        ops, apply_policy="auto", auto_threshold=90, review_threshold=60
    )

    assert gates == ["auto", "review", "suspect", "review"]
