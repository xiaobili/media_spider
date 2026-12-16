"""Metadata stage: NFO, image upload and STRM operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from app.adapters.base import build_endpoint_path
from app.core.paths import join_logical_path, normalize_logical_path
from app.domain.digests import canonical_text_digest
from app.domain.enums import ItemKind, OpKind
from app.domain.target import (
    TargetContext,
    TargetKey,
    normalize_target_context,
)
from app.pipeline import nfo as nfo_gen
from app.pipeline import strm as strm_gen
from app.pipeline.planning.ledger import TargetConflictError, TargetLedger
from app.pipeline.planning.models import OperationDraft
from app.pipeline.planning.naming import (
    NamedPlan,
    PlanInputs,
    _dirname,
    _iter_ancestor_dirs,
    _show_dir,
    _stem,
    gate_fields,
    library_context,
    make_payload,
)
from app.pipeline.planning.snapshot import DirectorySnapshot
from app.services import playback_service


def _strm_options(inputs: PlanInputs) -> dict[str, Any]:
    options = inputs.library.strm_options_json
    return options if isinstance(options, dict) else {}


def _nfo_style(inputs: PlanInputs) -> str:
    options = inputs.library.scan_options_json
    style = options.get("nfo_style") if isinstance(options, dict) else None
    return style if style in {"emby_full", "kodi_minimal"} else "emby_full"


def _adapter_path(inputs: PlanInputs, logical_path: str) -> str:
    return build_endpoint_path(
        inputs.endpoint.root_path, inputs.library.root_path, logical_path
    )


def _endpoint_root_context(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    endpoint_id = raw.get("endpoint_id")
    root_path = raw.get("root_path")
    if not endpoint_id or not root_path:
        return None
    if not isinstance(endpoint_id, str) or not isinstance(root_path, str):
        return None
    return {"endpoint_id": endpoint_id, "root_path": root_path}


def _target_details(
    candidates: Sequence[dict[str, Any]], default_context: TargetContext
) -> list[tuple[dict[str, Any], TargetContext]]:
    details: list[tuple[dict[str, Any], TargetContext]] = []
    seen: set[TargetContext] = set()
    for target in candidates:
        context = normalize_target_context(target, default_context)
        if context in seen:
            continue
        seen.add(context)
        details.append((target, context))
    return details


def _metadata_target_details(
    inputs: PlanInputs, default_context: TargetContext
) -> list[tuple[dict[str, Any], TargetContext]]:
    """Resolve metadata_target into target endpoint contexts."""
    options = _strm_options(inputs)
    mode = options.get("metadata_target")
    if mode not in {"source", "mirror", "both"}:
        return []
    candidates: list[dict[str, Any]] = []
    if mode in {"source", "both"}:
        candidates.append(library_context(inputs))
    if mode in {"mirror", "both"}:
        mirror = _endpoint_root_context(options.get("mirror") or {})
        if mirror is not None:
            candidates.append(mirror)
        else:
            raw_targets = options.get("strm_targets")
            if isinstance(raw_targets, list):
                for config in raw_targets:
                    target = _endpoint_root_context(config)
                    if target is not None:
                        candidates.append(target)
    return _target_details(candidates, default_context)


def _strm_target_details(
    inputs: PlanInputs, default_context: TargetContext
) -> list[tuple[dict[str, Any], TargetContext]]:
    options = _strm_options(inputs)
    candidates: list[dict[str, Any]] = []
    raw_targets = options.get("strm_targets")
    if isinstance(raw_targets, list):
        for config in raw_targets:
            target = _endpoint_root_context(config)
            if target is not None:
                candidates.append(target)
    return _target_details(candidates, default_context)


def collect_metadata_directories(
    inputs: PlanInputs,
    default_context: TargetContext,
    logical_target_dirs: Sequence[str],
) -> dict[TargetContext, set[str]]:
    """Collect metadata/STRM target directories for every foreign context."""
    contexts: dict[TargetContext, set[str]] = {}
    for _target, context in [
        *_metadata_target_details(inputs, default_context),
        *_strm_target_details(inputs, default_context),
    ]:
        if context == default_context:
            continue
        directories = contexts.setdefault(context, set())
        for directory in logical_target_dirs:
            directories.update(_iter_ancestor_dirs(directory))
    return contexts


def _metadata_payload(
    inputs: PlanInputs,
    reason: str,
    target: dict[str, Any],
    *,
    content: str | None = None,
    content_sha256: str | None = None,
    source_url: str | None = None,
    url_strategy: str | None = None,
    extra: dict[str, Any] | None = None,
    gate: dict[str, object] | None = None,
) -> dict[str, Any]:
    """Build a payload for a generated metadata op (NFO/poster/STRM)."""
    payload = make_payload(inputs, reason)
    payload["target"] = target
    if content is not None:
        payload["content"] = content
    if content_sha256 is not None:
        payload["content_sha256"] = content_sha256
    if source_url is not None:
        payload["source_url"] = source_url
    if url_strategy is not None:
        payload["url_strategy"] = url_strategy
    if extra:
        payload.update(extra)
    if gate:
        payload.update(gate)
    return payload


def _record_metadata_operation(
    operation: OperationDraft,
    *,
    ledger: TargetLedger,
    operations: list[OperationDraft],
    warnings: list[str],
    force_error: str | None = None,
) -> None:
    if force_error is not None:
        operations.append(replace(operation, status="failed", error=force_error))
        return
    before = len(ledger.operations())
    try:
        ledger.add(operation)
    except TargetConflictError as exc:
        warnings.append(str(exc))
        operations.append(replace(operation, status="failed", error=str(exc)))
        return
    if len(ledger.operations()) > before:
        operations.append(operation)


def _playback_reference(
    inputs: PlanInputs, target_video: str, url_strategy: str
) -> str:
    """Playback reference baked into STRM content at plan time."""
    if url_strategy == "resolver":
        token = playback_service.create_token(
            inputs.endpoint.id, _adapter_path(inputs, target_video)
        )
        base = inputs.public_base_url or ""
        return f"{base}/api/stream/{token}"
    logical_path = normalize_logical_path(target_video).lstrip("/")
    return f"/api/stream/{inputs.endpoint.id}/{logical_path}"


def plan_metadata_operations(
    inputs: PlanInputs,
    named: NamedPlan,
    ledger: TargetLedger,
    default_context: TargetContext,
) -> tuple[list[OperationDraft], dict[TargetKey, str], list[str]]:
    """Generate NFO / poster / STRM ops per library.strm_options_json.

    Returns the metadata operations, foreign (mirror/STRM) target directory
    owners that need a mkdir, and planning warnings.
    """
    operations: list[OperationDraft] = []
    foreign_dirs: dict[TargetKey, str] = {}
    warnings: list[str] = []
    options = _strm_options(inputs)
    metadata_targets = _metadata_target_details(inputs, default_context)
    unavailable_items: set[str] = set()
    unavailable_dirs: set[TargetKey] = set()
    for operation in named.operations:
        if (
            operation.status != "failed"
            or not operation.error
            or "目录不可用" not in operation.error
        ):
            continue
        if operation.item_id:
            unavailable_items.add(operation.item_id)
        if not operation.target_path:
            continue
        try:
            target_path = normalize_logical_path(operation.target_path)
        except ValueError:
            continue
        payload = operation.payload if isinstance(operation.payload, Mapping) else {}
        target_context = normalize_target_context(
            payload.get("target"), default_context
        )
        unavailable_dirs.add(
            TargetKey.build(target_context, _dirname(target_path))
        )

    def _leaf_failed(top: Any, leaf: Any) -> bool:
        if leaf.id in unavailable_items or top.id in unavailable_items:
            return True
        parent = inputs.by_id.get(leaf.parent_id) if leaf.parent_id else None
        return parent is not None and parent.id in unavailable_items

    def emit(
        *,
        item_id: str,
        role: str,
        logical_path: str,
        reason: str,
        content: str | None = None,
        source_url: str | None = None,
        targets: Sequence[tuple[dict[str, Any], TargetContext]],
        url_strategy: str | None = None,
        extra: dict[str, Any] | None = None,
        confidence: int | None = None,
        gate: dict[str, object] | None = None,
        force_fail: bool = False,
    ) -> None:
        for target, target_context in targets:
            if target_context != default_context:
                foreign_dirs.setdefault(
                    TargetKey.build(target_context, _dirname(logical_path)),
                    item_id,
                )
            kind = (
                OpKind.UPLOAD.value
                if source_url is not None
                else OpKind.WRITE_TEXT.value
            )
            content_sha256 = (
                canonical_text_digest(content)
                if kind == OpKind.WRITE_TEXT.value and content is not None
                else None
            )
            operation = OperationDraft(
                kind=kind,
                item_id=item_id,
                role=role,
                source_path=None,
                target_path=logical_path,
                payload=_metadata_payload(
                    inputs,
                    reason,
                    target,
                    content=content,
                    content_sha256=content_sha256,
                    source_url=source_url,
                    url_strategy=url_strategy,
                    extra=extra,
                    gate=gate,
                ),
                confidence=confidence,
                reason=reason,
                content_sha256=content_sha256,
            )
            failed = force_fail or (
                target_context == default_context
                and TargetKey.build(target_context, _dirname(logical_path))
                in unavailable_dirs
            )
            _record_metadata_operation(
                operation,
                ledger=ledger,
                operations=operations,
                warnings=warnings,
                force_error="目录不可用" if failed else None,
            )

    def emit_image(
        top_item: Any,
        item: Any,
        role: str,
        logical_path: str,
        url: Any,
        reason: str,
        targets: Sequence[tuple[dict[str, Any], TargetContext]],
        force_fail: bool = False,
    ) -> None:
        if not isinstance(url, str) or not url:
            return
        emit(
            item_id=item.id,
            role=role,
            logical_path=logical_path,
            reason=reason,
            source_url=url,
            targets=targets,
            confidence=top_item.confidence,
            gate=gate_fields(top_item),
            force_fail=force_fail,
        )

    def emit_show_images(
        top_item: Any,
        show_dir: str,
        metadata: Mapping[str, Any],
        targets: Sequence[tuple[dict[str, Any], TargetContext]],
        force_fail: bool = False,
    ) -> None:
        # Emit both the Emby-style names (folder/backdrop) and the
        # legacy Kodi/player names (poster/fanart) so either naming
        # convention is picked up without extra downloads.
        emit_image(
            top_item,
            top_item,
            "poster",
            join_logical_path(show_dir, "folder.jpg"),
            metadata.get("poster_url"),
            "上传海报",
            targets,
            force_fail=force_fail,
        )
        emit_image(
            top_item,
            top_item,
            "poster",
            join_logical_path(show_dir, "poster.jpg"),
            metadata.get("poster_url"),
            "上传海报",
            targets,
            force_fail=force_fail,
        )
        emit_image(
            top_item,
            top_item,
            "fanart",
            join_logical_path(show_dir, "backdrop.jpg"),
            metadata.get("backdrop_url"),
            "上传背景图",
            targets,
            force_fail=force_fail,
        )
        emit_image(
            top_item,
            top_item,
            "fanart",
            join_logical_path(show_dir, "fanart.jpg"),
            metadata.get("backdrop_url"),
            "上传背景图",
            targets,
            force_fail=force_fail,
        )
        emit_image(
            top_item,
            top_item,
            "other",
            join_logical_path(show_dir, "landscape.jpg"),
            metadata.get("landscape_url"),
            "上传横幅",
            targets,
            force_fail=force_fail,
        )
        emit_image(
            top_item,
            top_item,
            "other",
            join_logical_path(show_dir, "logo.png"),
            metadata.get("logo_url"),
            "上传 Logo",
            targets,
            force_fail=force_fail,
        )

    if metadata_targets:
        style = _nfo_style(inputs)
        for top, leaf, target_video in named.leaf_records:
            target_video_dir = _dirname(target_video)
            target_video_stem = _stem(target_video)
            is_movie = top.kind == ItemKind.MOVIE.value
            top_metadata = top.metadata_json or {}
            show_dir = _show_dir(target_video)
            top_gate = gate_fields(top)
            season = inputs.by_id.get(leaf.parent_id) if leaf.parent_id else None
            leaf_failed = _leaf_failed(top, leaf)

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
                gate=top_gate,
                force_fail=leaf_failed,
            )

            # container NFOs (tvshow.nfo / season.nfo and images)
            if not is_movie:
                emit(
                    item_id=top.id,
                    role="tvshow_nfo",
                    logical_path=join_logical_path(show_dir, "tvshow.nfo"),
                    reason="生成 NFO",
                    content=nfo_gen.tvshow_nfo(top_metadata, style=style),
                    targets=metadata_targets,
                    confidence=top.confidence,
                    gate=top_gate,
                    force_fail=leaf_failed,
                )
                emit_show_images(
                    top,
                    show_dir,
                    top_metadata,
                    metadata_targets,
                    force_fail=leaf_failed,
                )
                if season is not None and season.kind == ItemKind.SEASON.value:
                    season_number = (
                        season.season if season.season is not None else 1
                    )
                    season_metadata = dict(season.metadata_json or {})
                    season_metadata.setdefault("season", season_number)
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
                        gate=top_gate,
                        force_fail=leaf_failed,
                    )
                    emit_image(
                        top,
                        season,
                        "poster",
                        season_poster,
                        season_metadata.get("poster_url"),
                        "上传季海报",
                        metadata_targets,
                        force_fail=leaf_failed,
                    )
                thumb_name = target_video_stem + "-thumb.jpg"
                emit_image(
                    top,
                    leaf,
                    "poster",
                    join_logical_path(target_video_dir, thumb_name),
                    (leaf.metadata_json or {}).get("still_url"),
                    "上传剧照",
                    metadata_targets,
                    force_fail=leaf_failed,
                )

            # movie-level images
            if is_movie:
                emit_show_images(
                    top,
                    target_video_dir,
                    top_metadata,
                    metadata_targets,
                    force_fail=leaf_failed,
                )

    # STRM per strm_targets (independent of metadata_target)
    strm_targets = _strm_target_details(inputs, default_context)
    if strm_targets:
        url_strategy = options.get("url_strategy") or "resolver"
        template = options.get("content_template")
        if url_strategy == "resolver" and not inputs.public_base_url:
            warnings.append(
                "未配置 MEDIASPIDER_PUBLIC_BASE_URL，STRM 使用相对播放地址"
            )
        for top, leaf, target_video in named.leaf_records:
            playback_url = _playback_reference(inputs, target_video, url_strategy)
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
                gate=gate_fields(top),
                extra={
                    "playback_endpoint_id": inputs.endpoint.id,
                    "playback_path": _adapter_path(inputs, target_video),
                    **(
                        {"content_template": template}
                        if template is not None
                        else {}
                    ),
                },
                force_fail=_leaf_failed(top, leaf),
            )

    return operations, foreign_dirs, warnings


def _directory_unavailable(
    snapshot: DirectorySnapshot, context: TargetContext, logical_path: str
) -> bool:
    directory = _dirname(normalize_logical_path(logical_path))
    if directory == "/":
        return snapshot.exists(context, "/") is None
    while directory != "/":
        if snapshot.exists(context, directory) is None:
            return True
        directory = _dirname(directory)
    return False


def fail_unavailable_metadata_operations(
    operations: Sequence[OperationDraft],
    snapshot: DirectorySnapshot,
    default_context: TargetContext,
) -> list[OperationDraft]:
    """Mark pending metadata/STRM ops failed when their target dir is unavailable."""
    checked: list[OperationDraft] = []
    for operation in operations:
        if operation.status != "pending" or not operation.target_path:
            checked.append(operation)
            continue
        payload = operation.payload if isinstance(operation.payload, Mapping) else {}
        context = normalize_target_context(
            payload.get("target"), default_context
        )
        try:
            unavailable = _directory_unavailable(
                snapshot, context, operation.target_path
            )
        except ValueError:
            unavailable = False
        if unavailable:
            checked.append(replace(operation, status="failed", error="目录不可用"))
        else:
            checked.append(operation)
    return checked


__all__ = [
    "collect_metadata_directories",
    "fail_unavailable_metadata_operations",
    "plan_metadata_operations",
]
