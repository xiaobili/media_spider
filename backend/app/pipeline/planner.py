"""Planner: turn identified items + naming template into atomic operations."""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaEndpoint, build_endpoint_path
from app.core.errors import ValidationError
from app.core.paths import join_logical_path, normalize_logical_path
from app.db.models import Endpoint, Library, MediaFile, MediaItem
from app.domain.enums import ItemKind, MediaType, OpKind
from app.domain.naming import (
    DEFAULT_TEMPLATES,
    NamingError,
    render_with_fallback,
    sanitize_variable,
)
from app.pipeline.parser import parse_file, season_dir_index

EXCLUDED_STATUSES = {"missing", "ignored", "rejected"}
TOP_KINDS = {ItemKind.MOVIE.value, ItemKind.TV.value}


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


@dataclass(slots=True)
class PlanDraft:
    operations: list[OperationDraft] = field(default_factory=list)
    skipped_noop: int = 0
    top_item_ids: list[str] = field(default_factory=list)
    leaf_item_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _split_extension(name: str) -> tuple[str, str]:
    if "." not in name:
        return name, ""
    stem, _, extension = name.rpartition(".")
    if not stem:
        return name, ""
    return stem, "." + extension


def _stem(path: str) -> str:
    return _split_extension(_basename(path))[0]


def _extension(path: str) -> str:
    return _split_extension(_basename(path))[1]


def _with_suffix(path: str, counter: int) -> str:
    parent = _dirname(path)
    stem, extension = _split_extension(_basename(path))
    return join_logical_path(parent, f"{stem} ({counter}){extension}")


class Planner:
    def __init__(
        self,
        db: AsyncSession,
        library: Library,
        endpoint: Endpoint,
        adapter: MediaEndpoint,
        template: str,
    ) -> None:
        self.db = db
        self.library = library
        self.endpoint = endpoint
        self.adapter = adapter
        self.template = template
        self.media_type = MediaType(library.media_type)

    def _adapter_path(self, logical_path: str) -> str:
        return build_endpoint_path(
            self.endpoint.root_path, self.library.root_path, logical_path
        )

    def _payload(
        self,
        reason: str,
        *,
        file_id: str | None = None,
        size: int | None = None,
        mtime_ms: int | None = None,
        item_status: str | None = None,
    ) -> dict[str, Any]:
        context = {
            "endpoint_id": self.endpoint.id,
            "root_path": self.library.root_path,
        }
        payload: dict[str, Any] = {
            "source": context,
            "target": context,
            "backup": "if_exists",
            "reason": reason,
        }
        if file_id is not None:
            payload["source_file_id"] = file_id
        if size is not None:
            payload["source_size"] = size
        if mtime_ms is not None:
            payload["source_mtime_ms"] = mtime_ms
        if item_status is not None:
            payload["item_status"] = item_status
        return payload

    async def plan(self, item_ids: Sequence[str] | None) -> PlanDraft:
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
        by_parent: dict[str, list[MediaItem]] = defaultdict(list)
        for item in items:
            if item.parent_id:
                by_parent[item.parent_id].append(item)
        files_by_item: dict[str, list[MediaFile]] = defaultdict(list)
        for media_file in files:
            files_by_item[media_file.item_id].append(media_file)

        tops = self._select_tops(items, by_id, item_ids)
        draft = PlanDraft(top_item_ids=[top.id for top in tops])
        reserved: set[str] = set()
        target_dirs: dict[str, str] = {}
        dir_owner: dict[str, str] = {}
        file_ops: list[OperationDraft] = []

        for top in tops:
            leaves = self._leaves(top, by_parent)
            for leaf in leaves:
                draft.leaf_item_ids.append(leaf.id)
                leaf_files = files_by_item.get(leaf.id, [])
                videos = [item for item in leaf_files if item.role == "video"]
                if not videos:
                    draft.warnings.append(f"{leaf.source_path}: 没有视频文件")
                    continue
                if top.kind != ItemKind.MOVIE.value and leaf.episode_start is None:
                    draft.warnings.append(f"{leaf.source_path}: 缺少集号")
                    continue

                video = videos[0]
                context, template_media_type = self._context(top, leaf, video)
                if context is None:
                    draft.warnings.append(f"{video.path}: 无法构建命名上下文")
                    continue
                target_video, warning = render_with_fallback(
                    self.template_for(template_media_type),
                    DEFAULT_TEMPLATES[template_media_type],
                    context,
                )
                if warning:
                    draft.warnings.append(f"{video.path}: {warning}")
                reason = "按命名模板整理"
                if warning:
                    reason = f"{reason}（模板回退）"

                for video_file in videos:
                    target = target_video
                    resolved = await self._resolve_target(
                        video_file.path, target, reserved
                    )
                    if resolved is None:
                        draft.skipped_noop += 1
                        continue
                    file_ops.append(
                        OperationDraft(
                            kind=(
                                OpKind.RENAME.value
                                if _dirname(video_file.path) == _dirname(resolved)
                                else OpKind.MOVE.value
                            ),
                            item_id=leaf.id,
                            role="video",
                            source_path=video_file.path,
                            target_path=resolved,
                            payload=self._payload(
                                reason,
                                file_id=video_file.id,
                                size=video_file.size,
                                mtime_ms=video_file.mtime_ms,
                                item_status=leaf.status,
                            ),
                            confidence=top.confidence,
                            reason=reason,
                            source_file_id=video_file.id,
                            source_size=video_file.size,
                            source_mtime_ms=video_file.mtime_ms,
                        )
                    )
                    dir_owner.setdefault(_dirname(resolved), leaf.id)

                target_video_dir = _dirname(target_video)
                target_video_stem = _stem(target_video)
                source_video_stem = _stem(video.path)
                target_dirs[leaf.id] = target_video_dir
                if top.kind == ItemKind.MOVIE.value:
                    target_dirs[top.id] = target_video_dir
                else:
                    parent = by_id.get(leaf.parent_id) if leaf.parent_id else None
                    if parent is not None and parent.kind == ItemKind.SEASON.value:
                        target_dirs[parent.id] = target_video_dir
                    target_dirs[top.id] = self._show_dir(target_video)

                for media_file in leaf_files:
                    if media_file.role == "video":
                        continue
                    companion = self._companion_target(
                        media_file,
                        target_video_dir,
                        target_video_stem,
                        source_video_stem,
                    )
                    resolved = await self._resolve_target(
                        media_file.path, companion, reserved
                    )
                    if resolved is None:
                        draft.skipped_noop += 1
                        continue
                    file_ops.append(
                        OperationDraft(
                            kind=(
                                OpKind.RENAME.value
                                if _dirname(media_file.path) == _dirname(resolved)
                                else OpKind.MOVE.value
                            ),
                            item_id=leaf.id,
                            role=media_file.role,
                            source_path=media_file.path,
                            target_path=resolved,
                            payload=self._payload(
                                "跟随视频重命名",
                                file_id=media_file.id,
                                size=media_file.size,
                                mtime_ms=media_file.mtime_ms,
                                item_status=leaf.status,
                            ),
                            confidence=top.confidence,
                            reason="跟随视频重命名",
                            source_file_id=media_file.id,
                            source_size=media_file.size,
                            source_mtime_ms=media_file.mtime_ms,
                        )
                    )
                    dir_owner.setdefault(_dirname(resolved), leaf.id)

        file_ops.extend(
            await self._non_leaf_file_ops(
                tops, by_parent, files_by_item, target_dirs, dir_owner, reserved, draft
            )
        )

        mkdir_ops = await self._mkdir_ops(file_ops, dir_owner, draft)
        draft.operations = mkdir_ops + file_ops
        return draft

    def template_for(self, media_type: MediaType) -> str:
        if media_type == MediaType.MOVIE and self.media_type != MediaType.MOVIE:
            return DEFAULT_TEMPLATES[MediaType.MOVIE]
        return self.template

    def _select_tops(
        self, items: list[MediaItem], by_id: dict[str, MediaItem], item_ids: Sequence[str] | None
    ) -> list[MediaItem]:
        tops: list[MediaItem] = []
        if item_ids:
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
                tops.append(item)
            return tops

        for item in items:
            if item.kind in TOP_KINDS and item.status not in EXCLUDED_STATUSES:
                tops.append(item)
        tops.sort(key=lambda item: item.source_path)
        return tops

    def _leaves(
        self, top: MediaItem, by_parent: dict[str, list[MediaItem]]
    ) -> list[MediaItem]:
        if top.kind == ItemKind.MOVIE.value:
            return [top]
        leaves: list[MediaItem] = []
        stack = [top]
        while stack:
            current = stack.pop()
            for child in by_parent.get(current.id, []):
                if child.status in EXCLUDED_STATUSES:
                    continue
                if child.kind == ItemKind.EPISODE.value:
                    leaves.append(child)
                elif child.kind == ItemKind.SEASON.value:
                    stack.append(child)
        return leaves

    def _context(
        self, top: MediaItem, leaf: MediaItem, video: MediaFile
    ) -> tuple[dict[str, Any] | None, MediaType]:
        media_type = (
            MediaType.MOVIE
            if top.kind == ItemKind.MOVIE.value
            else self.media_type
        )
        parsed = None
        try:
            parsed = parse_file(video.path, media_type)
        except Exception:
            parsed = None

        metadata = top.metadata_json or {}
        leaf_metadata = leaf.metadata_json or {}
        title = (
            metadata.get("title")
            or top.parsed_title
            or (parsed.title if parsed is not None else None)
            or _dirname(video.path).rsplit("/", 1)[-1]
        )
        if not title:
            return None, media_type
        season = leaf.season if leaf.season is not None else 1
        episode = leaf.episode_start
        if media_type != MediaType.MOVIE and episode is None:
            return None, media_type
        episode_end = leaf.episode_end if leaf.episode_end is not None else episode
        episode_title = leaf_metadata.get("title") or (
            leaf.parsed_title if leaf.kind == ItemKind.EPISODE.value else None
        )
        year = metadata.get("year") or top.year
        original_title = metadata.get("original_title")
        context: dict[str, Any] = {
            "title": sanitize_variable(str(title)),
            "original_title": sanitize_variable(str(original_title))
            if original_title
            else None,
            "year": year,
            "season": season,
            "episode": episode,
            "episode_end": episode_end,
            "episode_title": sanitize_variable(str(episode_title))
            if episode_title
            else None,
            "resolution": sanitize_variable(parsed.resolution)
            if parsed and parsed.resolution
            else None,
            "source": sanitize_variable(parsed.source) if parsed and parsed.source else None,
            "video_codec": sanitize_variable(parsed.video_codec)
            if parsed and parsed.video_codec
            else None,
            "audio_codec": sanitize_variable(parsed.audio_codec)
            if parsed and parsed.audio_codec
            else None,
            "group": sanitize_variable(parsed.release_group)
            if parsed and parsed.release_group
            else None,
            "ext": _extension(video.path),
        }
        return context, media_type

    def _show_dir(self, target_video: str) -> str:
        dirs = [segment for segment in target_video.split("/") if segment][:-1]
        index = season_dir_index(dirs)
        if index is not None:
            return "/" + "/".join(dirs[:index]) if index > 0 else "/"
        return _dirname(target_video)

    def _companion_target(
        self,
        media_file: MediaFile,
        target_video_dir: str,
        target_video_stem: str,
        source_video_stem: str,
    ) -> str:
        name = _basename(media_file.path)
        stem, extension = _split_extension(name)
        if media_file.role == "subtitle":
            if stem == source_video_stem:
                return join_logical_path(target_video_dir, target_video_stem + extension)
            if stem.startswith(source_video_stem) and len(stem) > len(source_video_stem):
                suffix = stem[len(source_video_stem) :]
                if suffix[0] in "._- ":
                    return join_logical_path(
                        target_video_dir, target_video_stem + suffix + extension
                    )
            return join_logical_path(target_video_dir, name)
        if media_file.role == "nfo":
            if name.casefold() in {"movie.nfo", "tvshow.nfo", "season.nfo"}:
                return join_logical_path(target_video_dir, name)
            if stem == source_video_stem:
                return join_logical_path(target_video_dir, target_video_stem + extension)
            if stem.startswith(source_video_stem) and len(stem) > len(source_video_stem):
                suffix = stem[len(source_video_stem) :]
                if suffix[0] in "._- ":
                    return join_logical_path(
                        target_video_dir, target_video_stem + suffix + extension
                    )
            return join_logical_path(target_video_dir, name)
        return join_logical_path(target_video_dir, name)

    async def _non_leaf_file_ops(
        self,
        tops: Sequence[MediaItem],
        by_parent: dict[str, list[MediaItem]],
        files_by_item: dict[str, list[MediaFile]],
        target_dirs: dict[str, str],
        dir_owner: dict[str, str],
        reserved: set[str],
        draft: PlanDraft,
    ) -> list[OperationDraft]:
        operations: list[OperationDraft] = []
        for top in tops:
            if top.kind == ItemKind.MOVIE.value:
                continue
            containers = [top]
            stack = [top]
            while stack:
                current = stack.pop()
                for child in by_parent.get(current.id, []):
                    if (
                        child.kind == ItemKind.SEASON.value
                        and child.status not in EXCLUDED_STATUSES
                    ):
                        containers.append(child)
                        stack.append(child)
            for container in containers:
                target_dir = target_dirs.get(container.id)
                if target_dir is None:
                    continue
                for media_file in files_by_item.get(container.id, []):
                    target = join_logical_path(target_dir, _basename(media_file.path))
                    resolved = await self._resolve_target(
                        media_file.path, target, reserved
                    )
                    if resolved is None:
                        draft.skipped_noop += 1
                        continue
                    operations.append(
                        OperationDraft(
                            kind=(
                                OpKind.RENAME.value
                                if _dirname(media_file.path) == _dirname(resolved)
                                else OpKind.MOVE.value
                            ),
                            item_id=container.id,
                            role=media_file.role,
                            source_path=media_file.path,
                            target_path=resolved,
                            payload=self._payload(
                                "随条目目录整理",
                                file_id=media_file.id,
                                size=media_file.size,
                                mtime_ms=media_file.mtime_ms,
                                item_status=container.status,
                            ),
                            confidence=top.confidence,
                            reason="随条目目录整理",
                            source_file_id=media_file.id,
                            source_size=media_file.size,
                            source_mtime_ms=media_file.mtime_ms,
                        )
                    )
                    dir_owner.setdefault(_dirname(resolved), container.id)
        return operations

    async def _mkdir_ops(
        self,
        file_ops: Sequence[OperationDraft],
        dir_owner: dict[str, str],
        draft: PlanDraft,
    ) -> list[OperationDraft]:
        required = {
            _dirname(op.target_path)
            for op in file_ops
            if op.target_path is not None
        }
        required = {
            directory
            for directory in required
            if not any(
                other != directory and other.startswith(directory.rstrip("/") + "/")
                for other in required
            )
        }
        operations: list[OperationDraft] = []
        for directory in sorted(required):
            if directory == "/":
                continue
            info = await self.adapter.stat(self._adapter_path(directory))
            if info is not None:
                draft.skipped_noop += 1
                continue
            item_id = dir_owner.get(directory)
            operations.append(
                OperationDraft(
                    kind=OpKind.MKDIR.value,
                    item_id=item_id,
                    role=None,
                    source_path=None,
                    target_path=directory,
                    payload=self._payload("创建目标目录"),
                    confidence=None,
                    reason="创建目标目录",
                )
            )
        return operations

    async def preflight(
        self, operations: Sequence[OperationDraft]
    ) -> list[OperationDraft]:
        try:
            capabilities = await self.adapter.capabilities(refresh=False)
        except OSError as exc:
            return [
                replace(op, status="failed", error=f"端点不可用: {exc}")
                for op in operations
            ]
        return [await self._preflight_op(op, capabilities) for op in operations]

    async def _preflight_op(
        self, op: OperationDraft, capabilities: Any
    ) -> OperationDraft:
        if op.status == "skipped":
            return op
        if op.target_path is None:
            return replace(op, status="failed", error="缺少目标路径")
        if op.kind == OpKind.MKDIR.value:
            if not capabilities.mkdir:
                return replace(op, status="failed", error="端点不支持 mkdir")
            try:
                info = await self.adapter.stat(self._adapter_path(op.target_path))
            except OSError as exc:
                return replace(op, status="failed", error=f"端点不可用: {exc}")
            if info is not None:
                return replace(op, status="skipped", error=None)
            return op

        if op.source_path is None:
            return replace(op, status="failed", error="缺少源路径")
        required = capabilities.move if op.kind == OpKind.MOVE.value else capabilities.rename
        if not required:
            return replace(op, status="failed", error=f"端点不支持 {op.kind}")
        try:
            source_info = await self.adapter.stat(self._adapter_path(op.source_path))
        except OSError as exc:
            return replace(op, status="failed", error=f"端点不可用: {exc}")
        if source_info is None:
            return replace(op, status="failed", error="源文件不存在")
        if op.source_size is not None and source_info.size != op.source_size:
            return replace(op, status="failed", error="源文件大小已变化")
        if (
            op.source_mtime_ms is not None
            and source_info.mtime_ms is not None
            and source_info.mtime_ms != op.source_mtime_ms
        ):
            return replace(op, status="failed", error="源文件修改时间已变化")
        if op.source_path == op.target_path:
            return replace(op, status="skipped", error=None)
        try:
            target_info = await self.adapter.stat(self._adapter_path(op.target_path))
        except OSError as exc:
            return replace(op, status="failed", error=f"端点不可用: {exc}")
        if target_info is not None:
            return replace(op, status="failed", error="目标路径已存在")
        return op

    async def _resolve_target(
        self, source: str, target: str, reserved: set[str]
    ) -> str | None:
        normalized_source = normalize_logical_path(source)
        normalized_target = normalize_logical_path(target)
        if normalized_source == normalized_target:
            return None
        candidate = normalized_target
        counter = 0
        while candidate in reserved or await self._target_exists(candidate):
            counter += 1
            if counter > 1000:
                raise NamingError("目标路径冲突过多")
            candidate = _with_suffix(normalized_target, counter)
        reserved.add(candidate)
        return candidate

    async def _target_exists(self, path: str) -> bool:
        return await self.adapter.stat(self._adapter_path(path)) is not None
