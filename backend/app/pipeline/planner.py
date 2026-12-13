"""Planner: turn identified items + naming template into atomic operations."""

import asyncio
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import MediaEndpoint, build_endpoint_path, close_adapter
from app.core.errors import AppError, ValidationError
from app.core.paths import join_logical_path, normalize_logical_path
from app.db.models import ChangeOp, ChangeSet, Endpoint, Library, MediaFile, MediaItem
from app.domain.enums import ItemKind, MediaType, OpKind, OpStatus
from app.domain.naming import (
    DEFAULT_TEMPLATES,
    NamingError,
    render_with_fallback,
    sanitize_variable,
)
from app.pipeline import nfo as nfo_gen
from app.pipeline import strm as strm_gen
from app.pipeline.parser import parse_file, season_dir_index
from app.services import playback_service
from app.services.endpoint_service import build_adapter

EXCLUDED_STATUSES = {"missing", "ignored", "rejected"}
TOP_KINDS = {ItemKind.MOVIE.value, ItemKind.TV.value}
PREFLIGHT_CONCURRENCY = 8
DIR_LIST_PAGE_SIZE = 1000
_DATEADDED = re.compile(r"<dateadded>.*?</dateadded>")


@dataclass(frozen=True, slots=True)
class _AppliedWrite:
    """Content and post-write target state of the last applied write."""

    content: str
    size: int | None
    mtime_ms: int | None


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


def _same_written_content(existing: bytes, content: str) -> bool:
    """Compare written text, ignoring the volatile NFO ``dateadded`` stamp."""
    encoded = content.encode("utf-8")
    if existing == encoded:
        return True
    try:
        current = existing.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return _DATEADDED.sub("", current) == _DATEADDED.sub("", content)


def _unavailable_error(exc: OSError | AppError) -> str:
    message = exc.message if isinstance(exc, AppError) else str(exc)
    return f"端点不可用: {message}"


def _looks_missing(exc: AppError) -> bool:
    """Whether a failed directory listing means the directory does not exist."""
    message = exc.message.casefold()
    return any(token in message for token in ("not found", "不存在", "no such file"))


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
        public_base_url: str | None = None,
    ) -> None:
        self.db = db
        self.library = library
        self.endpoint = endpoint
        self.adapter = adapter
        self.template = template
        self.public_base_url = public_base_url
        self.media_type = MediaType(library.media_type)
        self._dir_names: dict[str, set[str]] = {}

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
        gate_fields: dict[str, object] | None = None,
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
        if gate_fields:
            payload.update(gate_fields)
        return payload

    def _gate_fields(self, top: MediaItem) -> dict[str, object]:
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

    def _metadata_payload(
        self,
        reason: str,
        target: dict[str, Any],
        *,
        content: str | None = None,
        source_url: str | None = None,
        url_strategy: str | None = None,
        extra: dict[str, Any] | None = None,
        gate_fields: dict[str, object] | None = None,
    ) -> dict[str, Any]:
        """Build a payload for a generated metadata op (NFO/poster/STRM).

        ``target`` names the endpoint/root the artifact is written to. Unlike
        rename/move there is no source file on the adapter, so ``source`` still
        points at the library context for traceability.
        """
        payload = self._payload(reason)
        payload["target"] = target
        if content is not None:
            payload["content"] = content
        if source_url is not None:
            payload["source_url"] = source_url
        if url_strategy is not None:
            payload["url_strategy"] = url_strategy
        if extra:
            payload.update(extra)
        if gate_fields:
            payload.update(gate_fields)
        return payload

    def _strm_options(self) -> dict[str, Any]:
        options = self.library.strm_options_json
        return options if isinstance(options, dict) else {}

    def _nfo_style(self) -> str:
        options = self.library.scan_options_json
        style = options.get("nfo_style") if isinstance(options, dict) else None
        return style if style in {"emby_full", "kodi_minimal"} else "emby_full"

    def _source_target_context(self) -> dict[str, Any]:
        return {
            "endpoint_id": self.endpoint.id,
            "root_path": self.library.root_path,
        }

    @staticmethod
    def _endpoint_root_context(config: dict[str, Any]) -> dict[str, Any] | None:
        endpoint_id = config.get("endpoint_id")
        root_path = config.get("root_path")
        if not endpoint_id or not root_path:
            return None
        return {"endpoint_id": endpoint_id, "root_path": root_path}

    def _metadata_targets(self) -> list[dict[str, Any]]:
        """Resolve metadata_target into the list of target endpoint contexts.

        When the mode includes the mirror but no dedicated ``mirror`` is
        configured, the STRM output roots act as the mirror. Emby/Jellyfin
        libraries pointed at a STRM mirror need the NFO and images next to the
        STRM files, so a STRM-only setup must still receive metadata. Targets
        are deduplicated because a STRM root may equal the source root.
        """
        options = self._strm_options()
        mode = options.get("metadata_target")
        if mode not in {"source", "mirror", "both"}:
            return []
        candidates: list[dict[str, Any]] = []
        if mode in {"source", "both"}:
            candidates.append(self._source_target_context())
        if mode in {"mirror", "both"}:
            mirror = self._endpoint_root_context(options.get("mirror") or {})
            if mirror is not None:
                candidates.append(mirror)
            else:
                for config in options.get("strm_targets") or []:
                    target = self._endpoint_root_context(config)
                    if target is not None:
                        candidates.append(target)
        targets: list[dict[str, Any]] = []
        for target in candidates:
            if target not in targets:
                targets.append(target)
        return targets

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
        leaf_records: list[tuple[MediaItem, MediaItem, str]] = []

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
                    target_video = resolved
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
                                gate_fields=self._gate_fields(top),
                            ),
                            confidence=top.confidence,
                            reason=reason,
                            source_file_id=video_file.id,
                            source_size=video_file.size,
                            source_mtime_ms=video_file.mtime_ms,
                        )
                    )
                    dir_owner.setdefault(_dirname(resolved), leaf.id)

                leaf_records.append((top, leaf, target_video))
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
                                gate_fields=self._gate_fields(top),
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

        metadata_ops, foreign_dirs, metadata_warnings = self._metadata_ops(
            tops, leaf_records, by_id
        )
        draft.warnings.extend(metadata_warnings)

        mkdir_ops = await self._mkdir_ops(file_ops, dir_owner, draft)
        mkdir_ops.extend(self._foreign_mkdir_ops(foreign_dirs))
        draft.operations = mkdir_ops + file_ops + metadata_ops
        return draft

    def _metadata_ops(
        self,
        tops: Sequence[MediaItem],
        leaf_records: Sequence[tuple[MediaItem, MediaItem, str]],
        by_id: dict[str, MediaItem],
    ) -> tuple[list[OperationDraft], dict[tuple[str, str, str], str], list[str]]:
        """Generate NFO / poster / STRM ops per library.strm_options_json.

        Returns the metadata ops, the foreign (mirror/strm) target directories
        that need a deduped mkdir, keyed by
        ``(endpoint_id, root_path, dir_path)`` mapped to the item that first
        required the directory, and planning warnings. The mkdir inherits that
        item so it groups with the item in the review UI instead of appearing
        as an unowned operation.
        """
        operations: list[OperationDraft] = []
        foreign_dirs: dict[tuple[str, str, str], str] = {}
        warnings: list[str] = []
        options = self._strm_options()
        metadata_targets = self._metadata_targets()
        source_context = self._source_target_context()

        def emit(
            *,
            item_id: str,
            role: str,
            logical_path: str,
            reason: str,
            content: str | None = None,
            source_url: str | None = None,
            targets: Sequence[dict[str, Any]],
            url_strategy: str | None = None,
            extra: dict[str, Any] | None = None,
            confidence: int | None = None,
            gate_fields: dict[str, object] | None = None,
        ) -> None:
            for target in targets:
                if target != source_context:
                    foreign_dirs.setdefault(
                        (target["endpoint_id"], target["root_path"], _dirname(logical_path)),
                        item_id,
                    )
                kind = OpKind.UPLOAD.value if source_url is not None else OpKind.WRITE_TEXT.value
                operations.append(
                    OperationDraft(
                        kind=kind,
                        item_id=item_id,
                        role=role,
                        source_path=None,
                        target_path=logical_path,
                        payload=self._metadata_payload(
                            reason,
                            target,
                            content=content,
                            source_url=source_url,
                            url_strategy=url_strategy,
                            extra=extra,
                            gate_fields=gate_fields,
                        ),
                        confidence=confidence,
                        reason=reason,
                    )
                )

        if metadata_targets:
            style = self._nfo_style()
            seen_containers: set[str] = set()

            def emit_image(
                item: MediaItem,
                role: str,
                logical_path: str,
                url: Any,
                reason: str,
            ) -> None:
                if not isinstance(url, str) or not url:
                    return
                emit(
                    item_id=item.id,
                    role=role,
                    logical_path=logical_path,
                    reason=reason,
                    source_url=url,
                    targets=metadata_targets,
                    confidence=top.confidence,
                    gate_fields=self._gate_fields(top),
                )

            def emit_show_images(show_dir: str, metadata: dict[str, Any]) -> None:
                # Emit both the Emby-style names (folder/backdrop) and the
                # legacy Kodi/player names (poster/fanart) so either naming
                # convention is picked up without extra downloads.
                emit_image(
                    top,
                    "poster",
                    join_logical_path(show_dir, "folder.jpg"),
                    metadata.get("poster_url"),
                    "上传海报",
                )
                emit_image(
                    top,
                    "poster",
                    join_logical_path(show_dir, "poster.jpg"),
                    metadata.get("poster_url"),
                    "上传海报",
                )
                emit_image(
                    top,
                    "fanart",
                    join_logical_path(show_dir, "backdrop.jpg"),
                    metadata.get("backdrop_url"),
                    "上传背景图",
                )
                emit_image(
                    top,
                    "fanart",
                    join_logical_path(show_dir, "fanart.jpg"),
                    metadata.get("backdrop_url"),
                    "上传背景图",
                )
                emit_image(
                    top,
                    "other",
                    join_logical_path(show_dir, "landscape.jpg"),
                    metadata.get("landscape_url"),
                    "上传横幅",
                )
                emit_image(
                    top,
                    "other",
                    join_logical_path(show_dir, "logo.png"),
                    metadata.get("logo_url"),
                    "上传 Logo",
                )

            for top, leaf, target_video in leaf_records:
                target_video_dir = _dirname(target_video)
                target_video_stem = _stem(target_video)
                is_movie = top.kind == ItemKind.MOVIE.value
                top_metadata = top.metadata_json or {}
                show_dir = self._show_dir(target_video)

                # leaf-level NFO (movie.nfo / <episode>.nfo)
                if is_movie:
                    nfo_content = nfo_gen.movie_nfo(top_metadata, style=style)
                    nfo_path = join_logical_path(target_video_dir, "movie.nfo")
                    role = "movie_nfo"
                else:
                    # Fall back to the item's own numbering (and parsed title)
                    # so an unscraped episode still yields a usable NFO instead
                    # of one without <title>/<season>/<episode>.
                    episode_metadata = dict(leaf.metadata_json or {})
                    if leaf.season is not None:
                        episode_metadata.setdefault("season", leaf.season)
                    if leaf.episode_start is not None:
                        episode_metadata.setdefault("episode", leaf.episode_start)
                    if not episode_metadata.get("title") and leaf.parsed_title:
                        episode_metadata["title"] = leaf.parsed_title
                    nfo_content = nfo_gen.episode_nfo(
                        episode_metadata,
                        showtitle=top_metadata.get("title"),
                        style=style,
                    )
                    nfo_path = join_logical_path(
                        target_video_dir, target_video_stem + ".nfo"
                    )
                    role = "episode_nfo"
                emit(
                    item_id=leaf.id,
                    role=role,
                    logical_path=nfo_path,
                    reason="生成 NFO",
                    content=nfo_content,
                    targets=metadata_targets,
                    confidence=top.confidence,
                    gate_fields=self._gate_fields(top),
                )

                # container NFOs (tvshow.nfo once per show, season.nfo once per season)
                if not is_movie:
                    if top.id not in seen_containers:
                        seen_containers.add(top.id)
                        emit(
                            item_id=top.id,
                            role="tvshow_nfo",
                            logical_path=join_logical_path(show_dir, "tvshow.nfo"),
                            reason="生成 NFO",
                            content=nfo_gen.tvshow_nfo(top_metadata, style=style),
                            targets=metadata_targets,
                            confidence=top.confidence,
                            gate_fields=self._gate_fields(top),
                        )
                        emit_show_images(show_dir, top_metadata)
                    season = by_id.get(leaf.parent_id) if leaf.parent_id else None
                    if season is not None and season.kind == ItemKind.SEASON.value:
                        season_number = (
                            season.season if season.season is not None else 1
                        )
                        season_metadata = dict(season.metadata_json or {})
                        season_metadata.setdefault("season", season_number)
                        if season.id not in seen_containers:
                            seen_containers.add(season.id)
                            season_poster = join_logical_path(
                                show_dir, f"season{season_number:02d}-poster.jpg"
                            )
                            emit(
                                item_id=season.id,
                                role="nfo",
                                logical_path=join_logical_path(
                                    target_video_dir, "season.nfo"
                                ),
                                reason="生成 NFO",
                                content=nfo_gen.season_nfo(season_metadata, style=style),
                                targets=metadata_targets,
                                confidence=top.confidence,
                                gate_fields=self._gate_fields(top),
                            )
                            emit_image(
                                season,
                                "poster",
                                season_poster,
                                season_metadata.get("poster_url"),
                                "上传季海报",
                            )
                    thumb_name = target_video_stem + "-thumb.jpg"
                    emit_image(
                        leaf,
                        "poster",
                        join_logical_path(target_video_dir, thumb_name),
                        (leaf.metadata_json or {}).get("still_url"),
                        "上传剧照",
                    )

                # movie-level images
                if is_movie:
                    emit_show_images(target_video_dir, top_metadata)

        # STRM per strm_targets (independent of metadata_target)
        strm_targets = [
            ctx
            for cfg in options.get("strm_targets") or []
            if (ctx := self._endpoint_root_context(cfg)) is not None
        ]
        if strm_targets:
            url_strategy = options.get("url_strategy") or "resolver"
            template = options.get("content_template")
            if url_strategy == "resolver" and not self.public_base_url:
                warnings.append(
                    "未配置 MEDIASPIDER_PUBLIC_BASE_URL，STRM 使用相对播放地址"
                )
            for top, leaf, target_video in leaf_records:
                playback_url = self._playback_reference(target_video, url_strategy)
                content = strm_gen.render_strm_content(playback_url, template)
                emit(
                    item_id=leaf.id,
                    role="strm",
                    logical_path=strm_gen.strm_filename(target_video),
                    reason="生成 STRM",
                    content=content,
                    targets=strm_targets,
                    url_strategy=url_strategy,
                    confidence=top.confidence,
                    gate_fields=self._gate_fields(top),
                    extra={
                        "playback_endpoint_id": self.endpoint.id,
                        "playback_path": self._adapter_path(target_video),
                        **({"content_template": template} if template is not None else {}),
                    },
                )

        return operations, foreign_dirs, warnings

    def _playback_reference(self, target_video: str, url_strategy: str) -> str:
        """Playback reference baked into STRM content at plan time.

        For ``resolver`` the STRM holds ``/api/stream/{token}`` where the token
        names the endpoint-relative target path; the executor renders the real
        URL at apply time for ``direct`` (the provider URL is not stable).
        """
        if url_strategy == "resolver":
            token = playback_service.create_token(
                self.endpoint.id, self._adapter_path(target_video)
            )
            base = self.public_base_url or ""
            return f"{base}/api/stream/{token}"
        logical_path = normalize_logical_path(target_video).lstrip("/")
        return f"/api/stream/{self.endpoint.id}/{logical_path}"

    def _foreign_mkdir_ops(
        self, foreign_dirs: dict[tuple[str, str, str], str]
    ) -> list[OperationDraft]:
        """One mkdir per foreign (mirror/strm) target directory, deduped.

        Each directory is owned by the item that first needed it so the
        operation stays attached to that item's review group.
        """
        operations: list[OperationDraft] = []
        for (endpoint_id, root_path, directory), item_id in sorted(foreign_dirs.items()):
            if directory == "/":
                continue
            target = {"endpoint_id": endpoint_id, "root_path": root_path}
            operations.append(
                OperationDraft(
                    kind=OpKind.MKDIR.value,
                    item_id=item_id,
                    role=None,
                    source_path=None,
                    target_path=directory,
                    payload=self._metadata_payload("创建目标目录", target),
                    reason="创建目标目录",
                )
            )
        return operations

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
                                gate_fields=self._gate_fields(top),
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
            source_capabilities = await self.adapter.capabilities(refresh=False)
        except (OSError, AppError) as exc:
            return [
                replace(op, status="failed", error=_unavailable_error(exc))
                for op in operations
            ]
        targets: dict[str, tuple[MediaEndpoint, Any, str]] = {}
        targets_lock = asyncio.Lock()
        upload_sources = await self._applied_upload_sources()
        written_contents = await self._applied_written_contents()
        semaphore = asyncio.Semaphore(PREFLIGHT_CONCURRENCY)

        async def check(op: OperationDraft) -> OperationDraft:
            async with semaphore:
                return await self._preflight_op(
                    op,
                    source_capabilities,
                    targets,
                    upload_sources,
                    written_contents,
                    targets_lock,
                )

        tasks = [asyncio.create_task(check(op)) for op in operations]
        try:
            return await asyncio.gather(*tasks)
        finally:
            # If one check raises, stop the rest before their adapters close.
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for adapter, _, _ in targets.values():
                await close_adapter(adapter)

    async def _applied_upload_sources(self) -> dict[tuple[str, str], str]:
        """Provider image URLs of the last applied upload per target.

        The target itself does not record where its bytes came from. Change
        history does: if the same URL was already uploaded to the same
        endpoint path, the image is unchanged and need not be sent again.
        """
        rows = (
            await self.db.execute(
                select(ChangeOp.target_path, ChangeOp.payload_json)
                .join(ChangeSet, ChangeSet.id == ChangeOp.changeset_id)
                .where(
                    ChangeSet.library_id == self.library.id,
                    ChangeOp.kind == OpKind.UPLOAD.value,
                    ChangeOp.status == OpStatus.APPLIED.value,
                )
                .order_by(ChangeOp.applied_at)
            )
        ).all()
        applied: dict[tuple[str, str], str] = {}
        for target_path, payload in rows:
            if not isinstance(target_path, str) or not isinstance(payload, dict):
                continue
            target = payload.get("target")
            endpoint_id = (
                target.get("endpoint_id") if isinstance(target, dict) else None
            )
            source_url = payload.get("source_url")
            if isinstance(endpoint_id, str) and isinstance(source_url, str):
                applied[(endpoint_id, target_path)] = source_url
        return applied

    async def _applied_written_contents(self) -> dict[tuple[str, str], _AppliedWrite]:
        """Content and post-write state of the last applied write per target.

        Comparing against this record avoids downloading the target during
        preflight. Providers such as Quark rate limit downloads (surfaced as
        HTTP 500), while writes remain available. A plan is only skipped when
        the recorded content matches and ``stat`` shows the same size and
        mtime, so external edits still get rewritten.
        """
        rows = (
            await self.db.execute(
                select(ChangeOp.target_path, ChangeOp.payload_json)
                .join(ChangeSet, ChangeSet.id == ChangeOp.changeset_id)
                .where(
                    ChangeSet.library_id == self.library.id,
                    ChangeOp.kind == OpKind.WRITE_TEXT.value,
                    ChangeOp.status == OpStatus.APPLIED.value,
                )
                .order_by(ChangeOp.applied_at)
            )
        ).all()
        applied: dict[tuple[str, str], _AppliedWrite] = {}
        for target_path, payload in rows:
            if not isinstance(target_path, str) or not isinstance(payload, dict):
                continue
            target = payload.get("target")
            endpoint_id = (
                target.get("endpoint_id") if isinstance(target, dict) else None
            )
            if not isinstance(endpoint_id, str):
                endpoint_id = self.endpoint.id
            content = payload.get("content")
            if not isinstance(content, str):
                continue
            size = payload.get("written_size")
            mtime_ms = payload.get("written_mtime_ms")
            applied[(endpoint_id, target_path)] = _AppliedWrite(
                content=content,
                size=size if isinstance(size, int) else None,
                mtime_ms=mtime_ms if isinstance(mtime_ms, int) else None,
            )
        return applied

    async def _preflight_context(
        self,
        context: Any,
        logical_path: str,
        source_capabilities: Any,
        targets: dict[str, tuple[MediaEndpoint, Any, str]],
        targets_lock: asyncio.Lock,
    ) -> tuple[MediaEndpoint, Any, str]:
        """Resolve the adapter, capabilities and adapter path for a payload context."""
        endpoint_id = context.get("endpoint_id") if isinstance(context, dict) else None
        root_path = context.get("root_path") if isinstance(context, dict) else None

        if not isinstance(endpoint_id, str) or endpoint_id == self.endpoint.id:
            if isinstance(root_path, str) and root_path != self.library.root_path:
                path = build_endpoint_path(
                    self.endpoint.root_path, root_path, logical_path
                )
            else:
                path = self._adapter_path(logical_path)
            return self.adapter, source_capabilities, path

        cached = targets.get(endpoint_id)
        if cached is None:
            async with targets_lock:
                cached = targets.get(endpoint_id)
                if cached is None:
                    endpoint = await self.db.get(Endpoint, endpoint_id)
                    if endpoint is None or not endpoint.enabled:
                        raise ValidationError(
                            f"目标端点不存在或已禁用: {endpoint_id}"
                        )
                    adapter = build_adapter(endpoint)
                    capabilities = await adapter.capabilities(refresh=False)
                    cached = (adapter, capabilities, endpoint.root_path)
                    targets[endpoint_id] = cached
        adapter, capabilities, endpoint_root = cached
        target_root = root_path if isinstance(root_path, str) else "/"
        return (
            adapter,
            capabilities,
            build_endpoint_path(endpoint_root, target_root, logical_path),
        )

    async def _preflight_op(
        self,
        op: OperationDraft,
        source_capabilities: Any,
        targets: dict[str, tuple[MediaEndpoint, Any, str]],
        upload_sources: dict[tuple[str, str], str],
        written_contents: dict[tuple[str, str], _AppliedWrite],
        targets_lock: asyncio.Lock,
    ) -> OperationDraft:
        if op.status == "skipped":
            return op
        if op.target_path is None:
            return replace(op, status="failed", error="缺少目标路径")
        try:
            adapter, capabilities, adapter_path = await self._preflight_context(
                op.payload.get("target"),
                op.target_path,
                source_capabilities,
                targets,
                targets_lock,
            )
        except (OSError, AppError) as exc:
            message = exc.message if isinstance(exc, AppError) else str(exc)
            return replace(op, status="failed", error=f"目标端点不可用: {message}")

        if op.kind == OpKind.MKDIR.value:
            if not capabilities.mkdir:
                return replace(op, status="failed", error="端点不支持 mkdir")
            try:
                info = await adapter.stat(adapter_path)
            except (OSError, AppError) as exc:
                return replace(op, status="failed", error=_unavailable_error(exc))
            if info is not None:
                return replace(op, status="skipped", error=None)
            return op

        if op.kind in {OpKind.WRITE_TEXT.value, OpKind.UPLOAD.value}:
            capability = (
                capabilities.write_text
                if op.kind == OpKind.WRITE_TEXT.value
                else capabilities.upload
            )
            if not capability:
                return replace(op, status="failed", error=f"端点不支持 {op.kind}")
            if op.kind == OpKind.WRITE_TEXT.value:
                content = op.payload.get("content")
                if not isinstance(content, str):
                    return replace(op, status="failed", error="write_text 缺少 content")
                if op.role == "strm":
                    # Resolver tokens are re-encrypted on every plan and direct
                    # URLs are resolved at apply time, so STRM content can never
                    # be compared reliably. An existing STRM is authoritative:
                    # never queue it for rewriting.
                    try:
                        target_info = await adapter.stat(adapter_path)
                    except (OSError, AppError) as exc:
                        return replace(
                            op, status="failed", error=_unavailable_error(exc)
                        )
                    if target_info is not None:
                        return replace(op, status="skipped", error=None)
                    return op
                if op.payload.get("url_strategy") == "direct":
                    # The provider URL is resolved at apply time, so the planned
                    # placeholder never matches the file on disk. Inspecting it
                    # would cost a download and can never produce a skip.
                    return op
                try:
                    target_info = await adapter.stat(adapter_path)
                except (OSError, AppError) as exc:
                    return replace(op, status="failed", error=_unavailable_error(exc))
                if target_info is not None:
                    context = op.payload.get("target")
                    endpoint_id = (
                        context.get("endpoint_id")
                        if isinstance(context, dict)
                        else None
                    )
                    if not isinstance(endpoint_id, str):
                        endpoint_id = self.endpoint.id
                    recorded_write = written_contents.get(
                        (endpoint_id, op.target_path)
                    )
                    if (
                        recorded_write is not None
                        and _same_written_content(
                            recorded_write.content.encode(), content
                        )
                        and recorded_write.size is not None
                        and recorded_write.size == target_info.size
                        and recorded_write.mtime_ms is not None
                        and recorded_write.mtime_ms == target_info.mtime_ms
                    ):
                        return replace(op, status="skipped", error=None)
            if op.kind == OpKind.UPLOAD.value:
                context = op.payload.get("target")
                endpoint_id = (
                    context.get("endpoint_id") if isinstance(context, dict) else None
                )
                source_url = op.payload.get("source_url")
                recorded = (
                    upload_sources.get((endpoint_id, op.target_path))
                    if isinstance(endpoint_id, str)
                    else None
                )
                if isinstance(source_url, str) and recorded == source_url:
                    try:
                        target_info = await adapter.stat(adapter_path)
                    except (OSError, AppError) as exc:
                        return replace(
                            op, status="failed", error=_unavailable_error(exc)
                        )
                    if target_info is not None:
                        return replace(op, status="skipped", error=None)
            return op

        if op.source_path is None:
            return replace(op, status="failed", error="缺少源路径")
        required = capabilities.move if op.kind == OpKind.MOVE.value else capabilities.rename
        if not required:
            return replace(op, status="failed", error=f"端点不支持 {op.kind}")
        try:
            source_adapter, _, source_adapter_path = await self._preflight_context(
                op.payload.get("source") or op.payload.get("target"),
                op.source_path,
                source_capabilities,
                targets,
                targets_lock,
            )
            source_info = await source_adapter.stat(source_adapter_path)
        except (OSError, AppError) as exc:
            message = exc.message if isinstance(exc, AppError) else str(exc)
            return replace(op, status="failed", error=f"端点不可用: {message}")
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
            target_info = await adapter.stat(adapter_path)
        except (OSError, AppError) as exc:
            return replace(op, status="failed", error=_unavailable_error(exc))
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
        """Check one target name via its directory listing, cached per directory.

        A plan checks thousands of candidate paths in a handful of target
        directories. Listing each directory once avoids one ``fs/get`` per
        candidate. Unknown listing errors fall back to an exact ``stat``.
        """
        directory = _dirname(path)
        names = self._dir_names.get(directory)
        if names is None:
            names = await self._list_directory_names(directory)
            if names is None:
                return await self.adapter.stat(self._adapter_path(path)) is not None
            self._dir_names[directory] = names
        return _basename(path) in names

    async def _list_directory_names(self, directory: str) -> set[str] | None:
        adapter_dir = self._adapter_path(directory)
        names: set[str] = set()
        page = 1
        try:
            while True:
                result = await self.adapter.list_dir(
                    adapter_dir, page=page, page_size=DIR_LIST_PAGE_SIZE
                )
                names.update(_basename(entry.path) for entry in result.entries)
                if not result.entries or len(names) >= result.total:
                    return names
                page += 1
        except FileNotFoundError:
            return set()
        except AppError as exc:
            return set() if _looks_missing(exc) else None
        except OSError:
            return None
