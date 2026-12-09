"""Scan reconciliation: path hits, external rename merging and missing files.

This module is pure: it compares the scanner output with recorded
``media_files`` rows and returns a plan. The scan service applies the plan.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from app.core.paths import join_logical_path
from app.pipeline.parser import ParsedFile

ParseFn = Callable[[str], ParsedFile | None]


@dataclass(frozen=True, slots=True)
class ScannedFile:
    path: str
    size: int
    mtime_ms: int | None
    hash: str | None
    role: str
    is_video: bool


@dataclass(frozen=True, slots=True)
class RecordedFile:
    id: str
    item_id: str
    path: str
    role: str
    size: int | None
    mtime_ms: int | None
    hash: str | None
    missing_since: str | None = None


@dataclass(frozen=True, slots=True)
class MergePair:
    old: RecordedFile
    new: ScannedFile


@dataclass(frozen=True, slots=True)
class ScanDiff:
    new: tuple[ScannedFile, ...] = ()
    changed: tuple[ScannedFile, ...] = ()
    unchanged: tuple[RecordedFile, ...] = ()
    merged: tuple[MergePair, ...] = ()
    missing: tuple[RecordedFile, ...] = ()


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


def _dirname(path: str) -> str:
    parent, _, _ = path.rpartition("/")
    return parent or "/"


def _extension(path: str) -> str:
    name = _basename(path)
    if "." not in name:
        return ""
    return "." + name.rsplit(".", 1)[1].casefold()


def _is_video(record: RecordedFile | ScannedFile) -> bool:
    if isinstance(record, ScannedFile):
        return record.is_video
    return record.role == "video"


def _same_content(old: RecordedFile, new: ScannedFile) -> bool:
    if old.hash and new.hash:
        return old.hash == new.hash
    if old.size is not None and new.size is not None and old.size != new.size:
        return False
    if old.mtime_ms is not None and new.mtime_ms is not None:
        return old.mtime_ms == new.mtime_ms
    return True


def _content_compatible(old: RecordedFile, new: ScannedFile) -> bool:
    if _extension(old.path) != _extension(new.path):
        return False
    if old.hash and new.hash:
        return old.hash == new.hash
    if old.size is not None and new.size is not None and old.size != new.size:
        return False
    if old.mtime_ms is not None and new.mtime_ms is not None:
        return old.mtime_ms == new.mtime_ms
    if old.size is None or new.size is None:
        return _basename(old.path) == _basename(new.path)
    return True


def _episode_compatible(
    old_path: str, new_path: str, parse_fn: ParseFn | None
) -> bool:
    if parse_fn is None:
        return True
    try:
        old_parsed = parse_fn(old_path)
        new_parsed = parse_fn(new_path)
    except Exception:
        return True
    if old_parsed is None or new_parsed is None:
        return True
    if (
        old_parsed.season is not None
        and new_parsed.season is not None
        and old_parsed.season != new_parsed.season
    ):
        return False
    return not (
        old_parsed.episode_start is not None
        and new_parsed.episode_start is not None
        and old_parsed.episode_start != new_parsed.episode_start
    )


def _compatible(old: RecordedFile, new: ScannedFile, parse_fn: ParseFn | None) -> bool:
    if not _content_compatible(old, new):
        return False
    if _is_video(old) and _is_video(new):
        return _episode_compatible(old.path, new.path, parse_fn)
    return True


def _pair_missing_with_new(
    missing: Sequence[RecordedFile],
    new_files: Sequence[ScannedFile],
    parse_fn: ParseFn | None,
) -> tuple[list[MergePair], list[ScannedFile], list[RecordedFile]]:
    by_hash: dict[str, list[int]] = defaultdict(list)
    by_size_time: dict[tuple[int | None, int | None], list[int]] = defaultdict(list)
    by_size_name: dict[tuple[int, str], list[int]] = defaultdict(list)
    for index, new_file in enumerate(new_files):
        if new_file.hash:
            by_hash[new_file.hash].append(index)
        by_size_time[(new_file.size, new_file.mtime_ms)].append(index)
        by_size_name[(new_file.size, _basename(new_file.path))].append(index)

    unmatched = set(range(len(new_files)))
    paired: list[MergePair] = []
    remaining_old: list[RecordedFile] = []

    for old in sorted(missing, key=lambda item: (not _is_video(item), item.path)):
        candidate_indices: set[int] = set()
        if old.hash:
            candidate_indices.update(by_hash.get(old.hash, []))
        candidate_indices.update(by_size_time.get((old.size, old.mtime_ms), []))
        if old.size is not None:
            candidate_indices.update(by_size_name.get((old.size, _basename(old.path)), []))
        candidates = [
            index
            for index in candidate_indices
            if index in unmatched and _compatible(old, new_files[index], parse_fn)
        ]

        if not candidates:
            remaining_old.append(old)
            continue

        chosen = candidates[0]
        if len(candidates) > 1:
            scored = sorted(
                (
                    fuzz.WRatio(_basename(old.path), _basename(new_files[index].path)),
                    index,
                )
                for index in candidates
            )
            best_score, best_index = scored[-1]
            if len(scored) > 1 and scored[-1][0] == scored[-2][0]:
                remaining_old.append(old)
                continue
            if best_score < 50:
                remaining_old.append(old)
                continue
            chosen = best_index

        unmatched.remove(chosen)
        paired.append(MergePair(old=old, new=new_files[chosen]))

    remaining_new = [new_files[index] for index in sorted(unmatched)]
    return paired, remaining_new, remaining_old


def _follow_companions(
    paired: list[MergePair],
    remaining_old: list[RecordedFile],
    remaining_new: list[ScannedFile],
) -> tuple[list[ScannedFile], list[RecordedFile]]:
    directory_map: dict[str, str] = {}
    conflicts: set[str] = set()
    for pair in paired:
        if not (_is_video(pair.old) or pair.new.is_video):
            continue
        old_dir = _dirname(pair.old.path)
        new_dir = _dirname(pair.new.path)
        if old_dir == new_dir:
            continue
        if old_dir in directory_map and directory_map[old_dir] != new_dir:
            conflicts.add(old_dir)
        else:
            directory_map[old_dir] = new_dir
    for conflict in conflicts:
        directory_map.pop(conflict, None)

    remaining_new_by_path = {item.path: item for item in remaining_new}
    for old in list(remaining_old):
        if _is_video(old):
            continue
        target_dir = directory_map.get(_dirname(old.path))
        if target_dir is None:
            continue
        target_path = join_logical_path(target_dir, _basename(old.path))
        new_file = remaining_new_by_path.pop(target_path, None)
        if new_file is None or new_file.is_video:
            continue
        paired.append(MergePair(old=old, new=new_file))
        remaining_old.remove(old)

    return list(remaining_new_by_path.values()), remaining_old


def _within_any(path: str, directories: Iterable[str]) -> bool:
    for directory in directories:
        if path == directory or path.startswith(directory.rstrip("/") + "/"):
            return True
    return False


def reconcile(
    scanned_files: Sequence[ScannedFile],
    recorded: Sequence[RecordedFile],
    *,
    ok_dirs: Iterable[str] = (),
    blocked_dirs: Iterable[str] = (),
    parse_fn: ParseFn | None = None,
) -> ScanDiff:
    ok_set = tuple(ok_dirs)
    blocked_set = tuple(blocked_dirs)
    recorded_by_path = {record.path: record for record in recorded}

    changed: list[ScannedFile] = []
    unchanged: list[RecordedFile] = []
    new_files: list[ScannedFile] = []
    seen_paths: set[str] = set()
    for scanned in scanned_files:
        seen_paths.add(scanned.path)
        old = recorded_by_path.get(scanned.path)
        if old is None:
            new_files.append(scanned)
        elif _same_content(old, scanned):
            unchanged.append(old)
        else:
            changed.append(scanned)

    missing_candidates = [
        record
        for record in recorded
        if record.path not in seen_paths
        and not _within_any(record.path, blocked_set)
        and (not ok_set or _within_any(record.path, ok_set))
    ]

    paired, remaining_new, remaining_old = _pair_missing_with_new(
        missing_candidates, new_files, parse_fn
    )
    remaining_new, remaining_old = _follow_companions(
        paired, remaining_old, remaining_new
    )

    return ScanDiff(
        new=tuple(sorted(remaining_new, key=lambda item: item.path)),
        changed=tuple(sorted(changed, key=lambda item: item.path)),
        unchanged=tuple(sorted(unchanged, key=lambda item: item.path)),
        merged=tuple(paired),
        missing=tuple(sorted(remaining_old, key=lambda item: item.path)),
    )
