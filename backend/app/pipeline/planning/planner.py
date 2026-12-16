"""Planner orchestrator: snapshot, naming, metadata and directories."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaEndpoint
from app.core.errors import ValidationError
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.domain.enums import MediaType
from app.domain.target import TargetContext
from app.pipeline.planning.directories import plan_directory_operations
from app.pipeline.planning.endpoints import EndpointResolver
from app.pipeline.planning.ledger import TargetLedger
from app.pipeline.planning.metadata import (
    collect_metadata_directories,
    fail_unavailable_metadata_operations,
    plan_metadata_operations,
)
from app.pipeline.planning.models import OperationDraft, PlanDraft
from app.pipeline.planning.naming import (
    EXCLUDED_STATUSES,
    TOP_KINDS,
    NamedPlan,
    PlanInputs,
    collect_named_directories,
    plan_named_operations,
)
from app.pipeline.planning.snapshot import DirectorySnapshot


class Planner:
    def __init__(
        self,
        db: AsyncSession,
        library: Library,
        endpoint: Endpoint,
        adapter: MediaEndpoint,
        template: str,
        *,
        public_base_url: str | None = None,
    ) -> None:
        self.db = db
        self.library = library
        self.endpoint = endpoint
        self.adapter = adapter
        self.template = template
        self.public_base_url = public_base_url
        self.media_type = MediaType(library.media_type)

    async def _load_inputs(
        self, item_ids: Sequence[str] | None
    ) -> PlanInputs:
        items = list(
            await self.db.scalars(
                select(MediaItem).where(MediaItem.library_id == self.library.id)
            )
        )
        files = list(
            await self.db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(
                    MediaItem.library_id == self.library.id,
                    MediaFile.missing_since.is_(None),
                )
            )
        )
        by_id = {item.id: item for item in items}
        if item_ids:
            plan_items: list[MediaItem] = []
            seen: set[str] = set()
            for item_id in item_ids:
                item = by_id.get(item_id)
                if item is None or item.library_id != self.library.id:
                    raise ValidationError("item_ids 包含不属于该媒体库的条目")
                if item.kind not in TOP_KINDS:
                    raise ValidationError("只能选择 movie / tv 条目")
                if item.status in EXCLUDED_STATUSES or item.id in seen:
                    continue
                seen.add(item.id)
                plan_items.append(item)
        else:
            plan_items = sorted(items, key=lambda item: item.source_path)
        by_parent: dict[str, list[MediaItem]] = {}
        for item in items:
            if item.parent_id:
                by_parent.setdefault(item.parent_id, []).append(item)
        files_by_item: dict[str, list[MediaFile]] = {}
        for media_file in files:
            files_by_item.setdefault(media_file.item_id, []).append(media_file)
        return PlanInputs(
            library=self.library,
            endpoint=self.endpoint,
            template=self.template,
            public_base_url=self.public_base_url,
            items=plan_items,
            files_by_item=files_by_item,
            by_id=by_id,
            by_parent=by_parent,
        )

    async def async_plan(
        self, item_ids: Sequence[str] | None
    ) -> tuple[PlanDraft, DirectorySnapshot, EndpointResolver]:
        inputs = await self._load_inputs(item_ids)
        default_context = TargetContext(self.endpoint.id, self.library.root_path)
        resolver = EndpointResolver(self.db, self.endpoint, self.adapter)
        try:
            dirs_by_context, logical_target_dirs = collect_named_directories(
                inputs, default_context
            )
            metadata_dirs = collect_metadata_directories(
                inputs,
                default_context,
                sorted(logical_target_dirs),
            )
            for context, directories in metadata_dirs.items():
                dirs_by_context.setdefault(context, set()).update(directories)
            snapshot = await DirectorySnapshot.preload(resolver, dirs_by_context)
            ledger = TargetLedger(default_context=default_context)
            named = plan_named_operations(
                inputs, snapshot, ledger, default_context
            )
            metadata_ops, foreign_owner, metadata_warnings = (
                plan_metadata_operations(inputs, named, ledger, default_context)
            )
            dir_owner = dict(named.dir_owner)
            for key, owner in foreign_owner.items():
                dir_owner.setdefault(key, owner)
            mkdir_ops, dir_skipped = plan_directory_operations(
                [*named.operations, *metadata_ops],
                snapshot,
                default_context,
                dir_owner,
            )
            metadata_ops = fail_unavailable_metadata_operations(
                metadata_ops, snapshot, default_context
            )
            warnings = [*named.warnings, *metadata_warnings]
            for warning in ledger.warnings():
                if warning not in warnings:
                    warnings.append(warning)
            draft = PlanDraft(
                operations=[*mkdir_ops, *named.operations, *metadata_ops],
                skipped_noop=named.skipped_noop + ledger.skipped_noop + dir_skipped,
                top_item_ids=named.top_item_ids,
                leaf_item_ids=named.leaf_item_ids,
                warnings=warnings,
            )
            return draft, snapshot, resolver
        except BaseException:
            await resolver.close()
            raise

    async def plan(self, item_ids: Sequence[str] | None) -> PlanDraft:
        draft, _snapshot, resolver = await self.async_plan(item_ids)
        try:
            return draft
        finally:
            await resolver.close()


__all__ = [
    "NamedPlan",
    "OperationDraft",
    "PlanDraft",
    "PlanInputs",
    "Planner",
]
