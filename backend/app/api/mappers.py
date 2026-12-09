"""ORM → response DTO mappers."""

from typing import Any, cast

from app.api.schemas import (
    RunAcceptedDTO,
    RunDTO,
    RunKindLiteral,
    RunStageLiteral,
    RunStatsDTO,
    RunStatusLiteral,
    ScanModeLiteral,
)
from app.db.models import Run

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
        status=cast(RunStatusLiteral, run.status),
        scan_mode=cast(ScanModeLiteral, run.scan_mode),
        scope_item_id=run.scope_item_id,
        events_url=f"/api/runs/{run.id}/events",
    )
