"""Naming stage: turn library items into target file operations."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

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
from app.domain.target import TargetContext, TargetKey
from app.pipeline.parser import parse_file, season_dir_index
from app.pipeline.planning.ledger import TargetConflictError, TargetLedger
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.snapshot import DirectorySnapshot

EXCLUDED_STATUSES = {"missing", "ignored", "rejected"}
TOP_KINDS = {ItemKind.MOVIE.value, ItemKind.TV.value}
@dataclass(slots=True)
class PlanInputs:
    library: Library
    endpoint: Endpoint
    template: str
    public_base_url: str | None
    items: list[MediaItem]
    files_by_item: dict[str, list[MediaFile]]
    by_id: dict[str, MediaItem]
    by_parent: dict[str, list[MediaItem]]
    item_ids: Sequence[str] | None = None


@dataclass(slots=True)
class NamedPlan:
    operations: list[OperationDraft] = field(default_factory=list)
    leaf_records: list[tuple[MediaItem, MediaItem, str]] = field(
        default_factory=list
    )
    top_item_ids: list[str] = field(default_factory=list)
    leaf_item_ids: list[str] = field(default_factory=list)
    target_dirs: dict[str, str] = field(default_factory=dict)
    dir_owner: dict[TargetKey, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    skipped_noop: int = 0


@dataclass(frozen=True, slots=True)
class _RenderedLeaf:
    top: MediaItem
    leaf: MediaItem
    videos: list[MediaFile]
    video: MediaFile
    target_video: str
    reason: str


@dataclass(slots=True)
class _RenderedNaming:
    tops: list[MediaItem]
    leaf_item_ids: list[str]
    leaves: list[_RenderedLeaf]
    warnings: list[str]


@dataclass(frozen=True, slots=True)
class _TargetResolution:
    path: str | None
    unavailable: bool = False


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


def context_dict(context: TargetContext) -> dict[str, str]:
    return {"endpoint_id": context.endpoint_id, "root_path": context.root_path}


def library_context(inputs: PlanInputs) -> dict[str, str]:
    return {
        "endpoint_id": inputs.endpoint.id,
        "root_path": inputs.library.root_path,
    }


def gate_fields(top: MediaItem) -> dict[str, object]:
    """Confidence-gating context for every operation of a top-level item."""
    fields: dict[str, object] = {"gate_status": top.status}
    metadata_year = (top.metadata_json or {}).get("year")
    if (
        isinstance(top.year, int)
        and isinstance(metadata_year, int)
        and abs(top.year - metadata_year) > 2
    ):
        fields["gate_hard_rule"] = True
    return fields


def make_payload(
    inputs: PlanInputs,
    reason: str,
    *,
    file_id: str | None = None,
    size: int | None = None,
    mtime_ms: int | None = None,
    item_status: str | None = None,
    gate_fields: dict[str, object] | None = None,
) -> dict[str, Any]:
    context = library_context(inputs)
    payload: dict[str, Any] = {
        "source": dict(context),
        "target": dict(context),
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
    if gate_fields:
        payload.update(gate_fields)
    return payload


def template_for(inputs: PlanInputs, media_type: MediaType) -> str:
    if (
        media_type == MediaType.MOVIE
        and MediaType(inputs.library.media_type) != MediaType.MOVIE
    ):
        return DEFAULT_TEMPLATES[MediaType.MOVIE]
    return inputs.template


def _select_tops(
    inputs: PlanInputs,
    tops_items: list[MediaItem],
    item_ids: Sequence[str] | None,
) -> list[MediaItem]:
    if item_ids:
        tops: list[MediaItem] = []
        seen: set[str] = set()
        for item_id in item_ids:
            item = inputs.by_id.get(item_id)
            if item is None or item.library_id != inputs.library.id:
                raise ValidationError("item_ids 包含不属于该媒体库的条目")
            if item.kind not in TOP_KINDS:
                raise ValidationError("只能选择 movie / tv 条目")
            if item.status in EXCLUDED_STATUSES or item.id in seen:
                continue
            seen.add(item.id)
            tops.append(item)
        return tops

    tops = [
        item
        for item in tops_items
        if item.kind in TOP_KINDS and item.status not in EXCLUDED_STATUSES
    ]
    tops.sort(key=lambda item: item.source_path)
    return tops


def _leaves(top: MediaItem, by_parent: dict[str, list[MediaItem]]) -> list[MediaItem]:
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
    inputs: PlanInputs,
    top: MediaItem,
    leaf: MediaItem,
    video: MediaFile,
) -> tuple[dict[str, Any] | None, MediaType]:
    media_type = (
        MediaType.MOVIE
        if top.kind == ItemKind.MOVIE.value
        else MediaType(inputs.library.media_type)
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
        "source": sanitize_variable(parsed.source)
        if parsed and parsed.source
        else None,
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


def _show_dir(target_video: str) -> str:
    dirs = [segment for segment in target_video.split("/") if segment][:-1]
    index = season_dir_index(dirs)
    if index is not None:
        return "/" + "/".join(dirs[:index]) if index > 0 else "/"
    return _dirname(target_video)


def _companion_target(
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


def _render_naming(inputs: PlanInputs) -> _RenderedNaming:
    tops = _select_tops(inputs, inputs.items, inputs.item_ids)
    rendered = _RenderedNaming(
        tops=tops,
        leaf_item_ids=[],
        leaves=[],
        warnings=[],
    )
    for top in tops:
        leaves = _leaves(top, inputs.by_parent)
        for leaf in leaves:
            rendered.leaf_item_ids.append(leaf.id)
            leaf_files = inputs.files_by_item.get(leaf.id, [])
            videos = [item for item in leaf_files if item.role == "video"]
            if not videos:
                rendered.warnings.append(f"{leaf.source_path}: 没有视频文件")
                continue
            if top.kind != ItemKind.MOVIE.value and leaf.episode_start is None:
                rendered.warnings.append(f"{leaf.source_path}: 缺少集号")
                continue

            video = videos[0]
            context, template_media_type = _context(inputs, top, leaf, video)
            if context is None:
                rendered.warnings.append(f"{video.path}: 无法构建命名上下文")
                continue
            target_video, warning = render_with_fallback(
                template_for(inputs, template_media_type),
                DEFAULT_TEMPLATES[template_media_type],
                context,
            )
            if warning:
                rendered.warnings.append(f"{video.path}: {warning}")
            reason = "按命名模板整理"
            if warning:
                reason = f"{reason}（模板回退）"
            rendered.leaves.append(
                _RenderedLeaf(
                    top=top,
                    leaf=leaf,
                    videos=videos,
                    video=video,
                    target_video=target_video,
                    reason=reason,
                )
            )
    return rendered


def _candidate_target_dirs(
    rendered: _RenderedNaming, inputs: PlanInputs
) -> dict[str, str]:
    target_dirs: dict[str, str] = {}
    for entry in rendered.leaves:
        top = entry.top
        leaf = entry.leaf
        target_video_dir = _dirname(entry.target_video)
        target_dirs[leaf.id] = target_video_dir
        if top.kind == ItemKind.MOVIE.value:
            target_dirs[top.id] = target_video_dir
        else:
            parent = inputs.by_id.get(leaf.parent_id) if leaf.parent_id else None
            if parent is not None and parent.kind == ItemKind.SEASON.value:
                target_dirs[parent.id] = target_video_dir
            target_dirs[top.id] = _show_dir(entry.target_video)
    return target_dirs


def _resolve_target(
    source: str,
    target: str,
    context: TargetContext,
    snapshot: DirectorySnapshot,
    reserved: set[TargetKey],
) -> _TargetResolution:
    normalized_source = normalize_logical_path(source)
    normalized_target = normalize_logical_path(target)
    if normalized_source == normalized_target:
        return _TargetResolution(path=None)
    candidate = normalized_target
    counter = 0
    while True:
        key = TargetKey.build(context, candidate)
        if key in reserved:
            counter += 1
        else:
            exists = snapshot.exists(context, candidate)
            if exists is None:
                return _TargetResolution(path=candidate, unavailable=True)
            if exists:
                counter += 1
            else:
                reserved.add(key)
                return _TargetResolution(path=candidate)
        if counter > 1000:
            raise NamingError("目标路径冲突过多")
        candidate = _with_suffix(normalized_target, counter)


def _add_operation(
    operation: OperationDraft,
    *,
    ledger: TargetLedger,
    operations: list[OperationDraft],
    warnings: list[str],
    default_context: TargetContext,
) -> None:
    if operation.status == "failed":
        operations.append(operation)
        return
    target_path = operation.target_path
    try:
        if (
            target_path is not None
            and operation.kind in {OpKind.RENAME.value, OpKind.MOVE.value}
        ):
            ledger.reserve(TargetKey.build(default_context, target_path))
        ledger.add(operation)
    except TargetConflictError as exc:
        warnings.append(str(exc))
        operations.append(replace(operation, status="failed", error=str(exc)))
        return
    operations.append(operation)


def _build_file_operation(
    inputs: PlanInputs,
    *,
    item_id: str,
    media_file: MediaFile,
    target_path: str,
    reason: str,
    top: MediaItem,
    item_status: str,
    unavailable: bool,
) -> OperationDraft:
    kind = (
        OpKind.RENAME.value
        if _dirname(media_file.path) == _dirname(target_path)
        else OpKind.MOVE.value
    )
    return OperationDraft(
        kind=kind,
        item_id=item_id,
        role=media_file.role,
        source_path=media_file.path,
        target_path=target_path,
        payload=make_payload(
            inputs,
            reason,
            file_id=media_file.id,
            size=media_file.size,
            mtime_ms=media_file.mtime_ms,
            item_status=item_status,
            gate_fields=gate_fields(top),
        ),
        confidence=top.confidence,
        reason=reason,
        source_file_id=media_file.id,
        source_size=media_file.size,
        source_mtime_ms=media_file.mtime_ms,
        status="failed" if unavailable else "pending",
        error="目录不可用" if unavailable else None,
    )


def plan_named_operations(
    inputs: PlanInputs,
    snapshot: DirectorySnapshot,
    ledger: TargetLedger,
    default_context: TargetContext,
) -> NamedPlan:
    rendered = _render_naming(inputs)
    warnings = list(rendered.warnings)
    operations: list[OperationDraft] = []
    leaf_records: list[tuple[MediaItem, MediaItem, str]] = []
    target_dirs: dict[str, str] = {}
    dir_owner: dict[TargetKey, str] = {}
    reserved: set[TargetKey] = set()
    skipped_noop = 0

    def add(operation: OperationDraft) -> None:
        _add_operation(
            operation,
            ledger=ledger,
            operations=operations,
            warnings=warnings,
            default_context=default_context,
        )

    for entry in rendered.leaves:
        top = entry.top
        leaf = entry.leaf
        videos = entry.videos
        video = entry.video
        target_video = entry.target_video
        reason = entry.reason
        leaf_files = inputs.files_by_item.get(leaf.id, [])

        for video_file in videos:
            resolution = _resolve_target(
                video_file.path,
                target_video,
                default_context,
                snapshot,
                reserved,
            )
            if resolution.path is None:
                skipped_noop += 1
                continue
            resolved = resolution.path
            target_video = resolved
            add(
                _build_file_operation(
                    inputs,
                    item_id=leaf.id,
                    media_file=video_file,
                    target_path=resolved,
                    reason=reason,
                    top=top,
                    item_status=leaf.status,
                    unavailable=resolution.unavailable,
                )
            )
            dir_owner.setdefault(
                TargetKey.build(default_context, _dirname(resolved)), leaf.id
            )

        leaf_records.append((top, leaf, target_video))
        target_video_dir = _dirname(target_video)
        target_video_stem = _stem(target_video)
        source_video_stem = _stem(video.path)
        target_dirs[leaf.id] = target_video_dir
        if top.kind == ItemKind.MOVIE.value:
            target_dirs[top.id] = target_video_dir
        else:
            parent = inputs.by_id.get(leaf.parent_id) if leaf.parent_id else None
            if parent is not None and parent.kind == ItemKind.SEASON.value:
                target_dirs[parent.id] = target_video_dir
            target_dirs[top.id] = _show_dir(target_video)

        for media_file in leaf_files:
            if media_file.role == "video":
                continue
            companion = _companion_target(
                media_file,
                target_video_dir,
                target_video_stem,
                source_video_stem,
            )
            resolution = _resolve_target(
                media_file.path,
                companion,
                default_context,
                snapshot,
                reserved,
            )
            if resolution.path is None:
                skipped_noop += 1
                continue
            resolved = resolution.path
            add(
                _build_file_operation(
                    inputs,
                    item_id=leaf.id,
                    media_file=media_file,
                    target_path=resolved,
                    reason="跟随视频重命名",
                    top=top,
                    item_status=leaf.status,
                    unavailable=resolution.unavailable,
                )
            )
            dir_owner.setdefault(
                TargetKey.build(default_context, _dirname(resolved)), leaf.id
            )

    for top in rendered.tops:
        if top.kind == ItemKind.MOVIE.value:
            continue
        containers = [top]
        stack = [top]
        while stack:
            current = stack.pop()
            for child in inputs.by_parent.get(current.id, []):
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
            for media_file in inputs.files_by_item.get(container.id, []):
                target = join_logical_path(target_dir, _basename(media_file.path))
                resolution = _resolve_target(
                    media_file.path,
                    target,
                    default_context,
                    snapshot,
                    reserved,
                )
                if resolution.path is None:
                    skipped_noop += 1
                    continue
                resolved = resolution.path
                add(
                    _build_file_operation(
                        inputs,
                        item_id=container.id,
                        media_file=media_file,
                        target_path=resolved,
                        reason="随条目目录整理",
                        top=top,
                        item_status=container.status,
                        unavailable=resolution.unavailable,
                    )
                )
                dir_owner.setdefault(
                    TargetKey.build(default_context, _dirname(resolved)), container.id
                )

    return NamedPlan(
        operations=operations,
        leaf_records=leaf_records,
        top_item_ids=[top.id for top in rendered.tops],
        leaf_item_ids=rendered.leaf_item_ids,
        target_dirs=target_dirs,
        dir_owner=dir_owner,
        warnings=warnings,
        skipped_noop=skipped_noop,
    )


def _iter_ancestor_dirs(directory: str) -> Sequence[str]:
    normalized = normalize_logical_path(directory)
    if normalized == "/":
        return ["/"]
    ancestors: list[str] = []
    current = normalized
    while current != "/":
        ancestors.append(current)
        parent, _, _ = current.rpartition("/")
        current = parent or "/"
    return ancestors


def collect_named_directories(
    inputs: PlanInputs, default_context: TargetContext
) -> tuple[dict[TargetContext, set[str]], set[str]]:
    """Collect every directory the naming stage may query or create."""
    rendered = _render_naming(inputs)
    target_dirs = _candidate_target_dirs(rendered, inputs)
    default_dirs: set[str] = set()
    source_dirs: set[str] = set()

    for entry in rendered.leaves:
        for media_file in inputs.files_by_item.get(entry.leaf.id, []):
            source_dirs.add(_dirname(media_file.path))
        default_dirs.add(_dirname(entry.target_video))
        if entry.top.kind != ItemKind.MOVIE.value:
            default_dirs.add(_show_dir(entry.target_video))

    for top in rendered.tops:
        if top.kind == ItemKind.MOVIE.value:
            continue
        containers = [top]
        stack = [top]
        while stack:
            current = stack.pop()
            for child in inputs.by_parent.get(current.id, []):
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
            default_dirs.add(target_dir)
            for media_file in inputs.files_by_item.get(container.id, []):
                source_dirs.add(_dirname(media_file.path))

    logical_target_dirs = set(target_dirs.values())
    target_with_ancestors: set[str] = set()
    for directory in default_dirs:
        target_with_ancestors.update(_iter_ancestor_dirs(directory))
    directories = source_dirs | target_with_ancestors
    return {default_context: directories}, logical_target_dirs


__all__ = [
    "NamedPlan",
    "PlanInputs",
    "collect_named_directories",
    "context_dict",
    "gate_fields",
    "library_context",
    "make_payload",
    "plan_named_operations",
    "template_for",
]
