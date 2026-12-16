"""Draft operation and plan models produced by planning stages."""

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True, slots=True)
class OperationDraft:
    kind: str
    item_id: str | None
    role: str | None
    source_path: str | None
    target_path: str | None
    payload: dict[str, Any]
    confidence: int | None = None
    reason: str | None = None
    source_file_id: str | None = None
    source_size: int | None = None
    source_mtime_ms: int | None = None
    status: str = "pending"
    error: str | None = None
    content_sha256: str | None = None


@dataclass(slots=True)
class PlanDraft:
    operations: list[OperationDraft] = field(default_factory=list)
    skipped_noop: int = 0
    top_item_ids: list[str] = field(default_factory=list)
    leaf_item_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
