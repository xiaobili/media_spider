"""Target ledger: converge candidate operations by target artifact key."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.errors import ValidationError
from app.core.paths import InvalidPathError, join_logical_path
from app.domain.digests import canonical_text_digest
from app.domain.enums import OpKind
from app.domain.target import TargetContext, TargetKey, normalize_target_context
from app.pipeline.planning.models import OperationDraft

_MOVE_KINDS = {OpKind.RENAME.value, OpKind.MOVE.value}


class TargetConflictError(Exception):
    """Two operations occupy the same target artifact with different content."""

    def __init__(
        self,
        key: TargetKey,
        existing_item_id: str | None = None,
        message: str | None = None,
    ) -> None:
        self.key = key
        self.existing_item_id = existing_item_id
        super().__init__(message or f"目标路径冲突: {key.path}")


@dataclass(frozen=True, slots=True)
class _Occupant:
    # None marks an exclusive occupancy (rename/move or explicit reserve).
    merge_key: tuple[str, str | None] | None
    item_id: str | None
    placeholder: bool = False


def _operation_payload(operation: Any) -> Mapping[str, Any]:
    payload = getattr(operation, "payload", None)
    if isinstance(payload, Mapping):
        return payload
    payload_json = getattr(operation, "payload_json", None)
    if isinstance(payload_json, Mapping):
        return payload_json
    return {}


class TargetLedger:
    """Collect operations keyed by :class:`TargetKey`, merging equal content."""

    def __init__(self, default_context: TargetContext | None = None) -> None:
        self._default_context = default_context
        self._occupants: dict[TargetKey, _Occupant] = {}
        self._operations: list[OperationDraft] = []
        self._skipped_noop = 0
        self._warnings: list[str] = []

    def reserve(self, key: TargetKey) -> None:
        existing = self._occupants.get(key)
        if existing is not None:
            self._raise_conflict(key, existing.item_id)
        self._occupants[key] = _Occupant(merge_key=None, item_id=None, placeholder=True)

    def add(self, operation: OperationDraft) -> None:
        payload = _operation_payload(operation)
        key = self._key_for(operation, payload)
        kind = str(getattr(operation, "kind", ""))
        item_id = getattr(operation, "item_id", None)
        merge_key = self._merge_key(kind, payload, operation)

        existing = self._occupants.get(key)
        if existing is not None:
            if existing.placeholder and kind in _MOVE_KINDS:
                # Rename/move targets are reserved before entering the ledger;
                # the operation itself claims the placeholder.
                self._occupants[key] = _Occupant(
                    merge_key=None, item_id=item_id
                )
                self._operations.append(operation)
                return
            if merge_key is not None and existing.merge_key == merge_key:
                self._skipped_noop += 1
                return
            self._raise_conflict(key, existing.item_id)

        self._occupants[key] = _Occupant(merge_key=merge_key, item_id=item_id)
        self._operations.append(operation)

    @property
    def skipped_noop(self) -> int:
        return self._skipped_noop

    def warnings(self) -> list[str]:
        return list(self._warnings)

    def operations(self) -> list[OperationDraft]:
        return list(self._operations)

    def _key_for(self, operation: Any, payload: Mapping[str, Any]) -> TargetKey:
        context = self._context_for(payload)
        target_path = getattr(operation, "target_path", None)
        if not isinstance(target_path, str) or not target_path:
            raise ValidationError("操作缺少目标路径")
        try:
            return TargetKey.build(context, target_path)
        except InvalidPathError as exc:
            raise ValidationError(f"目标路径不合法: {target_path}") from exc

    def _context_for(self, payload: Mapping[str, Any]) -> TargetContext:
        raw_target = payload.get("target")
        if self._default_context is not None:
            return normalize_target_context(raw_target, self._default_context)
        if isinstance(raw_target, TargetContext):
            return raw_target
        if isinstance(raw_target, Mapping):
            endpoint_id = raw_target.get("endpoint_id")
            root_path = raw_target.get("root_path")
            if (
                isinstance(endpoint_id, str)
                and endpoint_id
                and isinstance(root_path, str)
                and root_path
            ):
                try:
                    return TargetContext(endpoint_id, root_path)
                except InvalidPathError as exc:
                    raise ValidationError("操作目标上下文不合法") from exc
        raise ValidationError("操作缺少目标上下文")

    def _merge_key(
        self, kind: str, payload: Mapping[str, Any], operation: Any
    ) -> tuple[str, str | None] | None:
        if kind == OpKind.WRITE_TEXT.value:
            content = payload.get("content")
            if isinstance(content, str):
                return ("write_text", canonical_text_digest(content))
            sha = getattr(operation, "content_sha256", None)
            if not isinstance(sha, str):
                sha = payload.get("content_sha256")
            return ("write_text", sha if isinstance(sha, str) else None)
        if kind == OpKind.UPLOAD.value:
            source_url = payload.get("source_url")
            return (
                "upload",
                source_url if isinstance(source_url, str) else None,
            )
        if kind == OpKind.MKDIR.value:
            return ("mkdir", None)
        if kind in _MOVE_KINDS:
            return None
        return None

    def _raise_conflict(self, key: TargetKey, existing_item_id: str | None) -> None:
        location = join_logical_path(key.target_root, key.path)
        message = f"目标路径冲突: {location} ({key.endpoint_id})"
        if existing_item_id is not None:
            message = f"{message}，已被 {existing_item_id} 占用"
        self._warnings.append(message)
        raise TargetConflictError(key, existing_item_id, message)
