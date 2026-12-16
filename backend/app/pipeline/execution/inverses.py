"""Thin constructors for typed inverse records.

Every helper builds a complete Pydantic inverse model so callers cannot omit
the target location context or post-write stat fields.
"""

from __future__ import annotations

from app.domain.changeset import (
    DeleteInverse,
    MoveInverse,
    NoneInverse,
    RestoreBackupInverse,
    RmdirInverse,
    TargetLocation,
)
from app.domain.target import TargetContext
from app.domain.values import FileInfo


def target_location(context: TargetContext, path: str) -> TargetLocation:
    return TargetLocation(
        endpoint_id=context.endpoint_id,
        root_path=context.root_path,
        path=path,
    )


def build_delete_inverse(
    key: TargetLocation, info: FileInfo | None
) -> DeleteInverse:
    return DeleteInverse(
        target=key,
        size=info.size if info is not None else None,
        mtime_ms=info.mtime_ms if info is not None else None,
    )


def build_restore_backup_inverse(
    target: TargetLocation,
    *,
    backup_id: str,
    backup_sha256: str,
) -> RestoreBackupInverse:
    return RestoreBackupInverse(
        target=target,
        backup_id=backup_id,
        backup_sha256=backup_sha256,
    )


def build_rmdir_inverse(directory: TargetLocation) -> RmdirInverse:
    return RmdirInverse(directory=directory)


def build_move_inverse(
    original_source: TargetLocation, original_target: TargetLocation
) -> MoveInverse:
    return MoveInverse(
        original_source=original_source,
        original_target=original_target,
    )


def build_none_inverse() -> NoneInverse:
    return NoneInverse()
