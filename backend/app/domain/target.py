"""Normalized target context and target artifact key value objects."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from app.core.paths import InvalidPathError, normalize_logical_path


@dataclass(frozen=True, slots=True)
class TargetContext:
    endpoint_id: str
    root_path: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "root_path", normalize_logical_path(self.root_path))


@dataclass(frozen=True, slots=True)
class TargetKey:
    endpoint_id: str
    target_root: str
    path: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_root", normalize_logical_path(self.target_root))
        object.__setattr__(self, "path", normalize_logical_path(self.path))

    @classmethod
    def build(cls, context: TargetContext, logical_path: str) -> TargetKey:
        return cls(
            endpoint_id=context.endpoint_id,
            target_root=context.root_path,
            path=logical_path,
        )


def normalize_target_context(raw: Any, default: TargetContext) -> TargetContext:
    """Resolve a payload ``target`` context, falling back to library defaults."""
    if isinstance(raw, TargetContext):
        context = raw
    elif isinstance(raw, Mapping):
        endpoint_id = raw.get("endpoint_id")
        root_path = raw.get("root_path")
        if not isinstance(endpoint_id, str) or not endpoint_id:
            return default
        if not isinstance(root_path, str) or not root_path:
            return default
        try:
            normalized_root = normalize_logical_path(root_path)
        except InvalidPathError:
            return default
        context = TargetContext(endpoint_id, normalized_root)
    else:
        return default
    if (
        context.endpoint_id == default.endpoint_id
        and context.root_path == default.root_path
    ):
        return default
    return context


def _operation_field(operation: Any, name: str) -> Any:
    if isinstance(operation, Mapping):
        return operation.get(name)
    return getattr(operation, name, None)


def target_key_for(operation: Any, default: TargetContext) -> TargetKey | None:
    """Build the artifact key for an operation's target path and context."""
    target_path = _operation_field(operation, "target_path")
    if not isinstance(target_path, str) or not target_path:
        return None
    payload = _operation_field(operation, "payload_json")
    raw_target: Any = None
    if isinstance(payload, Mapping):
        raw_target = payload.get("target")
    elif payload is not None:
        raw_target = getattr(payload, "target", None)
    context = normalize_target_context(raw_target, default)
    try:
        return TargetKey.build(context, target_path)
    except InvalidPathError:
        return None
