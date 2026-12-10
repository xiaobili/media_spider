"""ORM → response DTO mappers."""

from typing import Any, cast

from app.api.schemas import (
    ApplyPolicyLiteral,
    ChangeOpDTO,
    ChangeOpGateLiteral,
    ChangeOpKindLiteral,
    ChangeOpRoleLiteral,
    ChangeOpStatusLiteral,
    ChangeSetDTO,
    ChangeSetStatsDTO,
    ChangeSetStatusLiteral,
    ChangeSetSummaryDTO,
    ItemSummaryDTO,
    RunAcceptedDTO,
    RunDTO,
    RunKindLiteral,
    RunStageLiteral,
    RunStatsDTO,
    RunStatusLiteral,
    ScanModeLiteral,
)
from app.db.models import ChangeOp, ChangeSet, Run

_STAT_KEYS = (
    "scanned",
    "processed",
    "skipped",
    "missing",
    "merged",
    "parsed",
    "matched",
    "needs_review",
    "rejected",
)


def stats_from_json(raw: dict[str, Any] | None) -> RunStatsDTO:
    data = raw or {}
    return RunStatsDTO(**{key: int(data.get(key, 0) or 0) for key in _STAT_KEYS})


def run_to_dto(run: Run) -> RunDTO:
    return RunDTO(
        id=run.id,
        library_id=run.library_id,
        kind=cast(RunKindLiteral, run.kind),
        scan_mode=cast(ScanModeLiteral, run.scan_mode),
        scope_item_id=run.scope_item_id,
        status=cast(RunStatusLiteral, run.status),
        stage=cast(RunStageLiteral, run.stage) if run.stage else None,
        stats=stats_from_json(run.stats_json),
        error=run.error,
        created_at=run.created_at,
        started_at=run.started_at,
        finished_at=run.finished_at,
    )


def run_accepted(run: Run) -> RunAcceptedDTO:
    return RunAcceptedDTO(
        id=run.id,
        kind=cast(RunKindLiteral, run.kind),
        status=cast(RunStatusLiteral, run.status),
        scan_mode=cast(ScanModeLiteral, run.scan_mode),
        scope_item_id=run.scope_item_id,
        events_url=f"/api/runs/{run.id}/events",
    )


def changeset_stats(raw: dict[str, Any] | None) -> ChangeSetStatsDTO:
    data = raw or {}
    return ChangeSetStatsDTO(
        selected=int(data.get("selected", 0) or 0),
        items=int(data.get("items", 0) or 0),
        ops=int(data.get("ops", 0) or 0),
        skipped_noop=int(data.get("skipped_noop", 0) or 0),
        auto=int(data.get("auto", 0) or 0),
        review=int(data.get("review", 0) or 0),
    )


def change_op_to_dto(operation: ChangeOp) -> ChangeOpDTO:
    payload = operation.payload_json or {}
    reason = payload.get("reason")
    gate = payload.get("gate")
    return ChangeOpDTO(
        id=operation.id,
        item_id=operation.item_id,
        kind=cast(ChangeOpKindLiteral, operation.kind),
        role=cast(ChangeOpRoleLiteral, operation.role) if operation.role else None,
        source_path=operation.source_path,
        target_path=operation.target_path,
        confidence=operation.confidence,
        gate=cast(ChangeOpGateLiteral, gate)
        if gate in {"auto", "review", "suspect"}
        else None,
        reason=reason if isinstance(reason, str) else None,
        status=cast(ChangeOpStatusLiteral, operation.status),
        error=operation.error,
        applied_at=operation.applied_at,
    )


def changeset_summary_to_dto(changeset: ChangeSet) -> ChangeSetSummaryDTO:
    return ChangeSetSummaryDTO(
        id=changeset.id,
        library_id=changeset.library_id,
        status=cast(ChangeSetStatusLiteral, changeset.status),
        policy=cast(ApplyPolicyLiteral, changeset.policy),
        stats=changeset_stats(changeset.stats_json),
        created_at=changeset.created_at,
        applied_at=changeset.applied_at,
        undone_at=changeset.undone_at,
    )


def changeset_to_dto(
    changeset: ChangeSet,
    operations: list[ChangeOp],
    items: list[ItemSummaryDTO] | None = None,
) -> ChangeSetDTO:
    summary = changeset_summary_to_dto(changeset)
    return ChangeSetDTO(
        **summary.model_dump(),
        operations=[change_op_to_dto(operation) for operation in operations],
        items=list(items or []),
    )
