"""Apply a scan result to media items and files."""

from collections import defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.base import close_adapter
from app.core.errors import ValidationError
from app.core.paths import join_logical_path
from app.core.time import utc_now_iso
from app.db.models import Endpoint, Library, MediaFile, MediaItem, Run
from app.domain.enums import ItemKind, ItemStatus, Layout, MediaType
from app.domain.values import compute_fingerprint
from app.pipeline.parser import (
    ParsedFile,
    detect_layout,
    parse_file,
    season_dir_index,
)
from app.pipeline.reconciler import (
    RecordedFile,
    ScanDiff,
    ScannedFile,
    reconcile,
)
from app.pipeline.scanner import (
    Scanner,
    ScanOptions,
    companion_role,
    logical_path,
)
from app.services.endpoint_service import build_adapter

_STRUCTURAL_KINDS = frozenset(
    {ItemKind.TV.value, ItemKind.SEASON.value, ItemKind.EPISODE.value}
)

# SQLite allows one writer. Committing every N rows (and before CPU-bound
# parsing) keeps a scan of a large library from holding the write lock for
# seconds while other writers (for example a changeset apply) wait on
# busy_timeout and fail with "database is locked".
_COMMIT_BATCH_SIZE = 200


@dataclass(slots=True)
class ScanStats:
    scanned: int = 0
    processed: int = 0
    skipped: int = 0
    missing: int = 0
    merged: int = 0
    parsed: int = 0

    def as_dict(self) -> dict[str, int]:
        return asdict(self)


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _stem(path: str) -> str:
    name = path.rpartition("/")[2]
    return name.rsplit(".", 1)[0] if "." in name else name


def _derive_dirs(layout: Layout, path: str) -> tuple[str, str | None]:
    segments = [segment for segment in path.split("/") if segment]
    if layout == Layout.TV_SEASON:
        dirs = segments[:-1]
        index = season_dir_index(dirs)
        if index is not None:
            show = "/" + "/".join(dirs[:index]) if index > 0 else "/"
            season = "/" + "/".join(dirs[: index + 1])
            return show, season
    if layout == Layout.ANIME_RELEASE and len(segments) > 1:
        return "/" + segments[0], None
    return _dirname(path), None


def _hierarchy_changed(
    item: MediaItem,
    path: str,
    media_type: MediaType,
    item_by_id: dict[str, MediaItem],
) -> bool:
    """Return True when a stored item's ancestry no longer matches its path.

    Uses only path-based layout detection (no guessit), so incremental scans
    can cheaply spot entries created by an older parser.
    """
    layout = detect_layout(path, media_type)
    if media_type == MediaType.MOVIE:
        return item.kind != ItemKind.MOVIE.value or item.source_path != _dirname(path)
    if item.kind != ItemKind.EPISODE.value:
        return True
    show_dir, season_dir = _derive_dirs(layout, path)
    parent = item
    if season_dir is not None:
        season = item_by_id.get(item.parent_id) if item.parent_id else None
        if (
            season is None
            or season.kind != ItemKind.SEASON.value
            or season.source_path != season_dir
        ):
            return True
        parent = season
    top = item_by_id.get(parent.parent_id) if parent.parent_id else None
    return top is None or top.kind != ItemKind.TV.value or top.source_path != show_dir


class ScanService:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def execute(self, run: Run, library: Library, endpoint: Endpoint) -> ScanStats:
        media_type = MediaType(library.media_type)
        options = ScanOptions.from_dict(library.scan_options_json)
        adapter = build_adapter(endpoint)
        library_root = join_logical_path(endpoint.root_path, library.root_path)
        scope_item = await self._load_scope(run, library)

        scan_root = (
            join_logical_path(library_root, scope_item.source_path)
            if scope_item is not None
            else library_root
        )
        try:
            scan_result = await Scanner(adapter, options).scan(scan_root)
        finally:
            await close_adapter(adapter)

        def to_logical(path: str) -> str:
            return logical_path(path, library_root)

        scanned = [
            ScannedFile(
                path=to_logical(info.path),
                size=info.size,
                mtime_ms=info.mtime_ms,
                hash=info.hash,
                role="video" if info.path in scan_result.videos else companion_role(info.path),
                is_video=info.path in scan_result.videos,
            )
            for info in scan_result.files.values()
        ]
        recorded = await self._load_recorded(library.id, scope_item)
        diff = reconcile(
            scanned,
            recorded,
            ok_dirs=[to_logical(path) for path in scan_result.ok_dirs],
            blocked_dirs=[
                to_logical(path)
                for path in frozenset(scan_result.failed_dirs | scan_result.skipped_dirs)
            ],
            parse_fn=lambda path: parse_file(path, media_type),
        )

        stats = ScanStats(scanned=len(scanned), merged=len(diff.merged), missing=len(diff.missing))
        stats.processed, stats.parsed = await self._apply(
            library, run, diff, scanned, media_type
        )
        await self._sync_statuses(library.id)
        await self.db.commit()

        if run.scan_mode == "incremental":
            stats.skipped = len(diff.unchanged)
        return stats

    async def _load_scope(self, run: Run, library: Library) -> MediaItem | None:
        if not run.scope_item_id:
            return None
        item = await self.db.get(MediaItem, run.scope_item_id)
        if item is None or item.library_id != library.id:
            raise ValidationError("scope_item_id 不属于该媒体库")
        if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
            raise ValidationError("单条目扫描只支持 movie / tv")
        return item

    async def _load_recorded(
        self, library_id: str, scope_item: MediaItem | None
    ) -> list[RecordedFile]:
        rows = (
            await self.db.execute(
                select(MediaFile, MediaItem)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(MediaItem.library_id == library_id)
            )
        ).all()
        recorded: list[RecordedFile] = []
        for media_file, item in rows:
            if scope_item is not None and not self._within(media_file.path, scope_item.source_path):
                continue
            recorded.append(
                RecordedFile(
                    id=media_file.id,
                    item_id=item.id,
                    path=media_file.path,
                    role=media_file.role,
                    size=media_file.size,
                    mtime_ms=media_file.mtime_ms,
                    hash=media_file.hash,
                    missing_since=media_file.missing_since,
                )
            )
        return recorded

    @staticmethod
    def _within(path: str, root: str) -> bool:
        return path == root or path.startswith(root.rstrip("/") + "/")

    async def _commit_if_due(self, index: int) -> None:
        if index % _COMMIT_BATCH_SIZE == 0:
            await self.db.commit()

    async def _commit_before_parsing(self) -> None:
        """End the previous item's write transaction before CPU-bound parsing.

        Parsing does not touch the database, so holding SQLite's single writer
        lock across it only blocks other writers (an apply, a session touch)
        until their ``busy_timeout`` expires and they fail with
        "database is locked".
        """
        await self.db.commit()

    async def _apply(
        self,
        library: Library,
        run: Run,
        diff: ScanDiff,
        scanned: list[ScannedFile],
        media_type: MediaType,
    ) -> tuple[int, int]:
        now = utc_now_iso()
        parse = lambda path: parse_file(path, media_type)  # noqa: E731
        scanned_by_path = {item.path: item for item in scanned}

        items = (
            await self.db.scalars(
                select(MediaItem).where(MediaItem.library_id == library.id)
            )
        ).all()
        item_by_key: dict[tuple[str, str], MediaItem] = {}
        item_by_id: dict[str, MediaItem] = {}
        items_by_path: dict[str, list[MediaItem]] = defaultdict(list)
        for item in items:
            item_by_id[item.id] = item
            items_by_path[item.source_path].append(item)
            key = (item.kind, item.source_path)
            current = item_by_key.get(key)
            if current is None or (
                current.status == ItemStatus.MISSING.value
                and item.status != ItemStatus.MISSING.value
            ):
                item_by_key[key] = item

        media_files = (
            await self.db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(MediaItem.library_id == library.id)
            )
        ).all()
        file_by_path = {media_file.path: media_file for media_file in media_files}
        files_by_path: dict[str, list[MediaFile]] = defaultdict(list)
        file_by_key: dict[tuple[str, str], MediaFile] = {}
        for media_file in media_files:
            files_by_path[media_file.path].append(media_file)
            file_by_key[(media_file.item_id, media_file.path)] = media_file

        video_index: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for media_file in media_files:
            if media_file.role == "video":
                video_index[_dirname(media_file.path)].append(
                    (_stem(media_file.path), media_file.item_id)
                )

        processed = 0

        for index, scanned_file in enumerate([*diff.new, *diff.changed], start=1):
            await self._commit_if_due(index)
            if not scanned_file.is_video:
                continue
            await self._commit_before_parsing()
            parsed = parse(scanned_file.path)
            if parsed.ignored:
                continue
            item = await self._ensure_video_item(
                library, media_type, parsed, scanned_file.path, item_by_key, items_by_path
            )
            self._update_leaf(item, parsed, scanned_file, library.id)
            await self._upsert_file(
                scanned_file,
                "video",
                item.id,
                now,
                file_by_path,
                files_by_path,
                file_by_key,
            )
            video_index[_dirname(scanned_file.path)].append(
                (_stem(scanned_file.path), item.id)
            )
            processed += 1

        for index, pair in enumerate(diff.merged, start=1):
            await self._commit_if_due(index)
            record = file_by_path.get(pair.old.path)
            if record is None:
                continue
            if pair.old.role == "video" or pair.new.is_video:
                await self._commit_before_parsing()
                parsed = parse(pair.new.path)
                merged_item = item_by_id.get(record.item_id)
                if merged_item is not None and not parsed.ignored:
                    if merged_item.kind == ItemKind.EPISODE.value:
                        merged_item.source_path = pair.new.path
                    elif merged_item.kind == ItemKind.MOVIE.value:
                        merged_item.source_path = _dirname(pair.new.path)
                    self._update_leaf(merged_item, parsed, pair.new, library.id)
                await self._move_file(
                    record,
                    pair.new,
                    now,
                    file_by_path,
                    files_by_path,
                    file_by_key,
                )
                video_index[_dirname(pair.new.path)].append(
                    (_stem(pair.new.path), record.item_id)
                )
                if not parsed.ignored:
                    processed += 1
            else:
                await self._move_file(
                    record,
                    pair.new,
                    now,
                    file_by_path,
                    files_by_path,
                    file_by_key,
                )

        if run.scan_mode == "full":
            for index, recorded in enumerate(diff.unchanged, start=1):
                await self._commit_if_due(index)
                if recorded.role != "video":
                    continue
                fresh_file = scanned_by_path.get(recorded.path)
                if fresh_file is None:
                    continue
                await self._commit_before_parsing()
                parsed = parse(recorded.path)
                if parsed.ignored:
                    continue
                # Re-derive the whole ancestry, not just the leaf: an app upgrade
                # can reclassify a directory (e.g. a season folder that used to be
                # parsed as a standalone show), and unchanged files must follow.
                item = await self._ensure_video_item(
                    library, media_type, parsed, recorded.path, item_by_key, items_by_path
                )
                self._update_leaf(item, parsed, fresh_file, library.id)
                processed += 1
        else:
            # Incremental scans normally leave unchanged files alone. Still repair
            # entries whose stored ancestry no longer matches how the current
            # parser reads the path, otherwise a parser upgrade can never heal an
            # incremental-only library. The check is regex-based, not guessit.
            for index, recorded in enumerate(diff.unchanged, start=1):
                await self._commit_if_due(index)
                if recorded.role != "video":
                    continue
                fresh_file = scanned_by_path.get(recorded.path)
                unchanged_item = item_by_id.get(recorded.item_id)
                if fresh_file is None or unchanged_item is None:
                    continue
                if not _hierarchy_changed(
                    unchanged_item, recorded.path, media_type, item_by_id
                ):
                    continue
                await self._commit_before_parsing()
                parsed = parse(recorded.path)
                if parsed.ignored:
                    continue
                item = await self._ensure_video_item(
                    library, media_type, parsed, recorded.path, item_by_key, items_by_path
                )
                self._update_leaf(item, parsed, fresh_file, library.id)
                processed += 1

        for index, recorded in enumerate(diff.unchanged, start=1):
            await self._commit_if_due(index)
            record = file_by_path.get(recorded.path)
            if record is not None:
                record.last_seen_at = now
                record.missing_since = None

        for index, scanned_file in enumerate([*diff.new, *diff.changed], start=1):
            await self._commit_if_due(index)
            if scanned_file.is_video:
                continue
            item_id = self._companion_item(scanned_file.path, video_index, item_by_key)
            if item_id is None:
                continue
            await self._upsert_file(
                scanned_file,
                scanned_file.role,
                item_id,
                now,
                file_by_path,
                files_by_path,
                file_by_key,
            )

        for index, recorded in enumerate(diff.missing, start=1):
            await self._commit_if_due(index)
            record = file_by_path.get(recorded.path)
            if record is not None and record.missing_since is None:
                record.missing_since = now

        return processed, processed

    async def _ensure_item(
        self,
        library: Library,
        kind: ItemKind,
        source_path: str,
        parent_id: str | None,
        item_by_key: dict[tuple[str, str], MediaItem],
        items_by_path: dict[str, list[MediaItem]],
    ) -> MediaItem:
        key = (kind.value, source_path)
        item = item_by_key.get(key)
        if item is not None:
            if item.status == ItemStatus.MISSING.value:
                item.status = ItemStatus.PARSED.value
            if parent_id is not None and item.parent_id != parent_id:
                item.parent_id = parent_id
            return item

        item = self._reuse_path_item(kind, source_path, item_by_key, items_by_path)
        if item is None:
            item = MediaItem(
                library_id=library.id,
                parent_id=parent_id,
                kind=kind.value,
                source_path=source_path,
                status=ItemStatus.PARSED.value,
            )
            self.db.add(item)
            await self.db.flush()
            items_by_path.setdefault(source_path, []).append(item)
        else:
            item.parent_id = parent_id
        item_by_key[key] = item
        return item

    @staticmethod
    def _reuse_path_item(
        kind: ItemKind,
        source_path: str,
        item_by_key: dict[tuple[str, str], MediaItem],
        items_by_path: dict[str, list[MediaItem]],
    ) -> MediaItem | None:
        """Reclassify an existing structural item that occupies the same path.

        A parser upgrade can change what a directory means (for example a
        ``【第四季】…`` folder that used to be a standalone ``tv`` item is now a
        ``season``). The live-path unique index allows only one live row per
        path, so the existing row is converted instead of creating a duplicate.
        Attached companion files stay with the row, and stale show-level match
        state is cleared because it no longer describes the item.
        """
        if kind.value not in _STRUCTURAL_KINDS:
            return None
        for other in items_by_path.get(source_path, ()):
            if (
                other.kind == kind.value
                or other.kind not in _STRUCTURAL_KINDS
                or other.status == ItemStatus.MISSING.value
            ):
                continue
            item_by_key.pop((other.kind, source_path), None)
            other.kind = kind.value
            other.confidence = None
            other.match_provider = None
            other.match_id = None
            other.metadata_json = {}
            other.year = None
            if kind != ItemKind.EPISODE:
                other.episode_start = None
                other.episode_end = None
            if kind != ItemKind.SEASON:
                other.season = None
            # Keep an explicit user decision; only reset machine-derived states.
            if other.status not in {
                ItemStatus.IGNORED.value,
                ItemStatus.REJECTED.value,
            }:
                other.status = ItemStatus.PARSED.value
            return other
        return None

    async def _ensure_video_item(
        self,
        library: Library,
        media_type: MediaType,
        parsed: ParsedFile,
        path: str,
        item_by_key: dict[tuple[str, str], MediaItem],
        items_by_path: dict[str, list[MediaItem]],
    ) -> MediaItem:
        if media_type == MediaType.MOVIE:
            item = await self._ensure_item(
                library, ItemKind.MOVIE, _dirname(path), None, item_by_key, items_by_path
            )
            self._apply_title(item, parsed)
            return item

        show_dir, season_dir = _derive_dirs(parsed.layout, path)
        top = await self._ensure_item(
            library, ItemKind.TV, show_dir, None, item_by_key, items_by_path
        )
        self._apply_title(top, parsed)

        parent = top
        if season_dir is not None:
            parent = await self._ensure_item(
                library,
                ItemKind.SEASON,
                season_dir,
                top.id,
                item_by_key,
                items_by_path,
            )
            if parsed.season is not None:
                parent.season = parsed.season

        episode = await self._ensure_item(
            library, ItemKind.EPISODE, path, parent.id, item_by_key, items_by_path
        )
        episode.season = parsed.season
        episode.episode_start = parsed.episode_start
        episode.episode_end = parsed.episode_end
        return episode

    @staticmethod
    def _apply_title(item: MediaItem, parsed: ParsedFile) -> None:
        if parsed.title:
            item.parsed_title = parsed.title
        if parsed.year is not None:
            item.year = parsed.year

    def _update_leaf(
        self,
        item: MediaItem,
        parsed: ParsedFile,
        scanned_file: ScannedFile,
        library_id: str,
    ) -> None:
        if item.kind in (ItemKind.MOVIE.value, ItemKind.TV.value):
            self._apply_title(item, parsed)
        if item.kind in (ItemKind.SEASON.value, ItemKind.EPISODE.value):
            item.season = parsed.season
            item.episode_start = parsed.episode_start
            item.episode_end = parsed.episode_end
        item.fingerprint = compute_fingerprint(
            library_id,
            scanned_file.path,
            scanned_file.size,
            scanned_file.mtime_ms or 0,
        )
        if item.status in {
            ItemStatus.MISSING.value,
            ItemStatus.DISCOVERED.value,
            ItemStatus.FAILED.value,
            ItemStatus.REJECTED.value,
        }:
            item.status = ItemStatus.PARSED.value
        if (
            "title missing" in parsed.warnings
            and item.kind in (ItemKind.MOVIE.value, ItemKind.TV.value)
            and item.status
            not in (
                ItemStatus.MATCHED.value,
                ItemStatus.PLANNED.value,
                ItemStatus.APPLIED.value,
            )
        ):
            item.status = ItemStatus.NEEDS_REVIEW.value

    async def _upsert_file(
        self,
        scanned_file: ScannedFile,
        role: str,
        item_id: str,
        now: str,
        file_by_path: dict[str, MediaFile],
        files_by_path: dict[str, list[MediaFile]],
        file_by_key: dict[tuple[str, str], MediaFile],
    ) -> None:
        path = scanned_file.path
        record = file_by_key.get((item_id, path))
        if record is None:
            record = file_by_path.get(path)
        if record is None:
            record = MediaFile(
                item_id=item_id,
                path=path,
                role=role,
                size=scanned_file.size,
                mtime_ms=scanned_file.mtime_ms,
                hash=scanned_file.hash,
                last_seen_at=now,
            )
            self.db.add(record)
            files_by_path[path].append(record)
        else:
            # One path must have one current row. Older scans could leave a
            # duplicate attached to another item (for example a file that was
            # once classified as a companion of its season folder). Drop those
            # rows before re-pointing this one, otherwise the unique
            # (item_id, path) constraint fires at the next flush.
            for stale in [
                row for row in files_by_path.get(path, ()) if row is not record
            ]:
                await self._drop_file(
                    stale, file_by_path, files_by_path, file_by_key
                )
            if file_by_key.get((record.item_id, path)) is record:
                file_by_key.pop((record.item_id, path))
            record.item_id = item_id
        record.role = role
        record.size = scanned_file.size
        record.mtime_ms = scanned_file.mtime_ms
        record.hash = scanned_file.hash
        record.last_seen_at = now
        record.missing_since = None
        file_by_path[path] = record
        file_by_key[(item_id, path)] = record

    async def _move_file(
        self,
        record: MediaFile,
        new_file: ScannedFile,
        now: str,
        file_by_path: dict[str, MediaFile],
        files_by_path: dict[str, list[MediaFile]],
        file_by_key: dict[tuple[str, str], MediaFile],
    ) -> None:
        old_path = record.path
        occupant = file_by_key.get((record.item_id, new_file.path))
        if occupant is not None and occupant is not record:
            # The target already has a row for this item: this record is the
            # duplicate, so drop it and refresh the surviving row.
            await self._drop_file(record, file_by_path, files_by_path, file_by_key)
            record = occupant
            file_by_path[record.path] = record
        else:
            if file_by_key.get((record.item_id, old_path)) is record:
                file_by_key.pop((record.item_id, old_path))
            if file_by_path.get(old_path) is record:
                file_by_path.pop(old_path, None)
            bucket = files_by_path.get(old_path)
            if bucket is not None:
                bucket[:] = [row for row in bucket if row is not record]
                if not bucket:
                    files_by_path.pop(old_path, None)
            for stale in [
                row
                for row in files_by_path.get(new_file.path, ())
                if row is not record
            ]:
                await self._drop_file(
                    stale, file_by_path, files_by_path, file_by_key
                )
            record.path = new_file.path
            files_by_path[new_file.path].append(record)
            file_by_path[new_file.path] = record
            file_by_key[(record.item_id, new_file.path)] = record
        record.size = new_file.size
        record.mtime_ms = new_file.mtime_ms
        record.hash = new_file.hash
        record.last_seen_at = now
        record.missing_since = None

    async def _drop_file(
        self,
        record: MediaFile,
        file_by_path: dict[str, MediaFile],
        files_by_path: dict[str, list[MediaFile]],
        file_by_key: dict[tuple[str, str], MediaFile],
    ) -> None:
        """Remove a stale duplicate row before its path is reassigned."""
        if file_by_key.get((record.item_id, record.path)) is record:
            file_by_key.pop((record.item_id, record.path))
        if file_by_path.get(record.path) is record:
            file_by_path.pop(record.path, None)
        bucket = files_by_path.get(record.path)
        if bucket is not None:
            bucket[:] = [row for row in bucket if row is not record]
            if not bucket:
                files_by_path.pop(record.path, None)
        if record in self.db.new:
            self.db.expunge(record)
        else:
            await self.db.delete(record)

    @staticmethod
    def _companion_item(
        path: str,
        video_index: dict[str, list[tuple[str, str]]],
        item_by_key: dict[tuple[str, str], MediaItem],
    ) -> str | None:
        parent = _dirname(path)
        stem = _stem(path)
        best: tuple[str, str] | None = None
        for video_stem, item_id in video_index.get(parent, []):
            if (
                stem == video_stem
                or stem.startswith((video_stem + ".", video_stem + " ", video_stem + "-"))
            ) and (best is None or len(video_stem) > len(best[0])):
                best = (video_stem, item_id)
        if best is not None:
            return best[1]

        movie_item = item_by_key.get((ItemKind.MOVIE.value, parent))
        if movie_item is not None:
            return movie_item.id

        directory = parent
        while True:
            for kind in (ItemKind.SEASON.value, ItemKind.TV.value):
                item = item_by_key.get((kind, directory))
                if item is not None:
                    return item.id
            if directory == "/":
                return None
            directory = _dirname(directory)

    async def _sync_statuses(self, library_id: str) -> None:
        items = (
            await self.db.scalars(
                select(MediaItem).where(MediaItem.library_id == library_id)
            )
        ).all()
        files = (
            await self.db.scalars(
                select(MediaFile)
                .join(MediaItem, MediaFile.item_id == MediaItem.id)
                .where(MediaItem.library_id == library_id)
            )
        ).all()
        live_item_ids = {
            media_file.item_id for media_file in files if media_file.missing_since is None
        }
        children: dict[str, list[MediaItem]] = defaultdict(list)
        for item in items:
            if item.parent_id:
                children[item.parent_id].append(item)

        cache: dict[str, bool] = {}

        def has_live(item: MediaItem) -> bool:
            if item.id in cache:
                return cache[item.id]
            if item.kind in (ItemKind.MOVIE.value, ItemKind.EPISODE.value):
                result = item.id in live_item_ids
            else:
                result = item.id in live_item_ids or any(
                    has_live(child) for child in children[item.id]
                )
            cache[item.id] = result
            return result

        for index, item in enumerate(items, start=1):
            await self._commit_if_due(index)
            if item.status == ItemStatus.IGNORED.value:
                continue
            if has_live(item):
                if item.status == ItemStatus.MISSING.value:
                    item.status = ItemStatus.PARSED.value
            else:
                item.status = ItemStatus.MISSING.value


def scan_stats_payload(stats: ScanStats) -> dict[str, Any]:
    return stats.as_dict()
