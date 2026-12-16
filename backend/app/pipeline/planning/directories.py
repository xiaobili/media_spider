"""Directory stage: derive required mkdir operations from target paths."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from app.core.paths import normalize_logical_path
from app.domain.enums import OpKind, OpStatus
from app.domain.target import (
    TargetContext,
    TargetKey,
    normalize_target_context,
)
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.snapshot import DirectorySnapshot


def _parent(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _ancestor_dirs(directory: str) -> list[str]:
    normalized = normalize_logical_path(directory)
    ancestors: list[str] = []
    current = normalized
    while current != "/":
        ancestors.append(current)
        current = _parent(current)
    return ancestors


def _context_dict(context: TargetContext) -> dict[str, str]:
    return {"endpoint_id": context.endpoint_id, "root_path": context.root_path}


def _operation_context(
    operation: OperationDraft, default_context: TargetContext
) -> TargetContext:
    payload = operation.payload if isinstance(operation.payload, Mapping) else {}
    raw_target = payload.get("target")
    return normalize_target_context(raw_target, default_context)


def plan_directory_operations(
    operations: Sequence[OperationDraft],
    snapshot: DirectorySnapshot,
    default_context: TargetContext,
    dir_owner: Mapping[TargetKey, str],
) -> tuple[list[OperationDraft], int]:
    """Create mkdir operations for missing ancestor directories of pending ops."""
    pending_targets: list[tuple[TargetKey, TargetContext]] = []
    for operation in operations:
        if operation.kind == OpKind.MKDIR.value:
            continue
        if operation.status != OpStatus.PENDING.value:
            continue
        if operation.target_path is None or not operation.target_path:
            continue
        context = _operation_context(operation, default_context)
        try:
            target_path = normalize_logical_path(operation.target_path)
        except ValueError:
            continue
        key = TargetKey.build(context, target_path)
        pending_targets.append((key, context))

    required: dict[TargetKey, TargetContext] = {}
    for target_key, context in pending_targets:
        for directory in _ancestor_dirs(_parent(target_key.path)):
            if directory == "/":
                continue
            directory_key = TargetKey.build(context, directory)
            required.setdefault(directory_key, context)

    def is_needed(directory_key: TargetKey) -> bool:
        prefix = directory_key.path.rstrip("/") + "/"
        return any(
            target_key.endpoint_id == directory_key.endpoint_id
            and target_key.target_root == directory_key.target_root
            and (
                target_key.path == directory_key.path
                or target_key.path.startswith(prefix)
            )
            for target_key, _context in pending_targets
        )

    def depth(key: TargetKey) -> int:
        return len(key.path.strip("/").split("/"))

    operations_out: list[OperationDraft] = []
    skipped = 0
    for key in sorted(
        required,
        key=lambda item: (
            depth(item),
            item.endpoint_id,
            item.target_root,
            item.path,
        ),
    ):
        if not is_needed(key):
            continue
        context = required[key]
        exists = snapshot.exists(context, key.path)
        if exists is True:
            skipped += 1
            continue
        source_context = _context_dict(default_context)
        target_context = _context_dict(context)
        payload = {
            "source": source_context,
            "target": target_context,
            "backup": "if_exists",
            "reason": "创建目标目录",
        }
        item_id = dir_owner.get(key)
        if exists is None:
            operations_out.append(
                OperationDraft(
                    kind=OpKind.MKDIR.value,
                    item_id=item_id,
                    role=None,
                    source_path=None,
                    target_path=key.path,
                    payload=payload,
                    confidence=None,
                    reason="创建目标目录",
                    status="failed",
                    error="目录不可用",
                )
            )
            continue
        operations_out.append(
            OperationDraft(
                kind=OpKind.MKDIR.value,
                item_id=item_id,
                role=None,
                source_path=None,
                target_path=key.path,
                payload=payload,
                confidence=None,
                reason="创建目标目录",
            )
        )
    return operations_out, skipped


__all__ = ["plan_directory_operations"]
