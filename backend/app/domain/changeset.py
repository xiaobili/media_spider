"""Typed changeset operation payloads and inverse records.

Payloads are stored in ``ChangeOp.payload_json`` and validated when written and
when read back. Unknown fields are retained (``extra="allow"``) so existing
payload keys used by the UI and non-modeled metadata survive a round trip.

Inverses are a strict discriminated union keyed by ``kind``. Malformed or
unknown inverse records raise :class:`InvalidInverseError` so callers can treat
the operation as not undoable rather than guessing.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, cast

from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

GateKind = Literal["auto", "review", "suspect"]
PayloadKind = Literal["mkdir", "rename", "move", "write_text", "upload"]

_PAYLOAD_KIND_ADAPTER = TypeAdapter(PayloadKind)


class TargetRef(BaseModel):
    endpoint_id: str
    root_path: str


class TargetLocation(TargetRef):
    path: str


class _PayloadBase(BaseModel):
    model_config = ConfigDict(extra="allow")

    reason: str | None = None
    enabled: bool = True
    gate: GateKind | None = None
    target: TargetRef


class MkdirPayload(_PayloadBase):
    kind: Literal["mkdir"] = "mkdir"


class MovePayload(_PayloadBase):
    kind: Literal["move", "rename"] = "move"
    source: TargetRef | None = None
    source_size: int | None = None
    source_mtime_ms: int | None = None


class WriteTextPayload(_PayloadBase):
    kind: Literal["write_text"] = "write_text"
    content: str
    content_sha256: str
    url_strategy: str | None = None
    content_template: str | None = None
    playback_endpoint_id: str | None = None
    playback_path: str | None = None


class UploadPayload(_PayloadBase):
    kind: Literal["upload"] = "upload"
    source_url: str | None = None
    local_path: str | None = None


PayloadUnion = MkdirPayload | MovePayload | WriteTextPayload | UploadPayload

_PAYLOAD_MODELS: dict[str, type[_PayloadBase]] = {
    "mkdir": MkdirPayload,
    "rename": MovePayload,
    "move": MovePayload,
    "write_text": WriteTextPayload,
    "upload": UploadPayload,
}


class InvalidInverseError(ValueError):
    """Raised when a persisted inverse record is malformed or unrecognized."""


class _InverseBase(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MoveInverse(_InverseBase):
    kind: Literal["move"] = "move"
    original_source: TargetLocation
    original_target: TargetLocation


class DeleteInverse(_InverseBase):
    kind: Literal["delete"] = "delete"
    target: TargetLocation
    size: int | None = None
    mtime_ms: int | None = None


class RestoreBackupInverse(_InverseBase):
    kind: Literal["restore_backup"] = "restore_backup"
    target: TargetLocation
    backup_id: str
    backup_sha256: str


class RmdirInverse(_InverseBase):
    kind: Literal["rmdir"] = "rmdir"
    directory: TargetLocation


class NoneInverse(_InverseBase):
    kind: Literal["none"] = "none"


Inverse = MoveInverse | DeleteInverse | RestoreBackupInverse | RmdirInverse | NoneInverse

_INVERSE_MODELS: dict[str, type[_InverseBase]] = {
    "move": MoveInverse,
    "delete": DeleteInverse,
    "restore_backup": RestoreBackupInverse,
    "rmdir": RmdirInverse,
    "none": NoneInverse,
}


def parse_payload(kind: str, raw: Mapping[str, Any]) -> PayloadUnion:
    """Validate a persisted payload for ``kind`` into its typed model."""
    _PAYLOAD_KIND_ADAPTER.validate_python(kind)
    data = dict(raw)
    data.setdefault("kind", kind)
    return cast(PayloadUnion, _PAYLOAD_MODELS[kind].model_validate(data))


def parse_inverse(raw: Mapping[str, Any] | None) -> Inverse:
    """Validate a persisted inverse record; wrap failures as InvalidInverseError."""
    if not isinstance(raw, Mapping):
        raise InvalidInverseError("inverse 必须是对象")
    kind = raw.get("kind")
    model = _INVERSE_MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        raise InvalidInverseError(f"未知或缺失的 inverse kind: {kind!r}")
    try:
        return cast(Inverse, model.model_validate(dict(raw)))
    except ValidationError as exc:
        raise InvalidInverseError(f"inverse 校验失败: {exc}") from exc


def inverse_to_dict(inverse: Inverse) -> dict[str, Any]:
    """Serialize an inverse model for persistence in ``inverse_json``."""
    return inverse.model_dump(mode="json")
