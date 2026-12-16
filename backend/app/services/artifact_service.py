"""Persistence helpers for the known target artifact ledger."""

from collections.abc import Sequence

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.core.time import utc_now_iso
from app.db.models import TargetArtifact
from app.domain.target import TargetKey


def _predicate(key: TargetKey) -> ColumnElement[bool]:
    return and_(
        TargetArtifact.endpoint_id == key.endpoint_id,
        TargetArtifact.target_root == key.target_root,
        TargetArtifact.path == key.path,
    )


async def _load_one(db: AsyncSession, key: TargetKey) -> TargetArtifact | None:
    result = await db.execute(select(TargetArtifact).where(_predicate(key)))
    return result.scalar_one_or_none()


async def load_artifacts(
    db: AsyncSession, keys: Sequence[TargetKey]
) -> dict[TargetKey, TargetArtifact]:
    unique_keys = list(dict.fromkeys(keys))
    if not unique_keys:
        return {}
    result = await db.execute(
        select(TargetArtifact).where(or_(*[_predicate(key) for key in unique_keys]))
    )
    artifacts: dict[TargetKey, TargetArtifact] = {}
    for row in result.scalars().all():
        key = TargetKey(row.endpoint_id, row.target_root, row.path)
        artifacts[key] = row
    return artifacts


async def record_artifact(
    db: AsyncSession,
    *,
    key: TargetKey,
    content_sha256: str,
    source_url: str | None,
    size: int | None,
    mtime_ms: int | None,
    op_id: str,
    changeset_id: str,
) -> None:
    artifact = await _load_one(db, key)
    if artifact is None:
        artifact = TargetArtifact(
            endpoint_id=key.endpoint_id,
            target_root=key.target_root,
            path=key.path,
        )
        db.add(artifact)
    artifact.content_sha256 = content_sha256
    artifact.source_url = source_url
    artifact.size = size
    artifact.mtime_ms = mtime_ms
    artifact.last_op_id = op_id
    artifact.last_changeset_id = changeset_id
    artifact.updated_at = utc_now_iso()
    await db.flush()


async def delete_artifact(db: AsyncSession, key: TargetKey) -> None:
    artifact = await _load_one(db, key)
    if artifact is not None:
        await db.delete(artifact)
        await db.flush()


async def move_artifact(db: AsyncSession, source: TargetKey, target: TargetKey) -> None:
    if source == target:
        return
    artifact = await _load_one(db, source)
    if artifact is None:
        return
    existing = await _load_one(db, target)
    if existing is not None:
        destination = existing
    else:
        destination = TargetArtifact(
            endpoint_id=target.endpoint_id,
            target_root=target.target_root,
            path=target.path,
        )
        db.add(destination)
    destination.content_sha256 = artifact.content_sha256
    destination.source_url = artifact.source_url
    destination.size = artifact.size
    destination.mtime_ms = artifact.mtime_ms
    destination.last_op_id = artifact.last_op_id
    destination.last_changeset_id = artifact.last_changeset_id
    destination.updated_at = utc_now_iso()
    await db.delete(artifact)
    await db.flush()
