"""Depth-first scanner with filtering and pagination."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from app.adapters.base import MediaEndpoint
from app.core.paths import join_logical_path
from app.domain.values import FileInfo

DEFAULT_VIDEO_EXTS = (
    ".mkv",
    ".mp4",
    ".avi",
    ".ts",
    ".m2ts",
    ".mov",
    ".wmv",
    ".webm",
    ".flv",
    ".iso",
)
DEFAULT_COMPANION_EXTS = (".srt", ".ass", ".ssa", ".nfo", ".jpg", ".jpeg", ".png")
DEFAULT_IGNORE_PATTERNS = ("Sample", "Trailers", "Featurettes", "@eaDir")


@dataclass(frozen=True, slots=True)
class ScanOptions:
    default_scan_mode: str = "incremental"
    min_size_mb: int = 50
    max_depth: int = 12
    ignore_patterns: tuple[str, ...] = DEFAULT_IGNORE_PATTERNS
    follow_symlinks: bool = False
    hash_mode: str = "off"
    video_exts: tuple[str, ...] = DEFAULT_VIDEO_EXTS
    companion_exts: tuple[str, ...] = DEFAULT_COMPANION_EXTS

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> "ScanOptions":
        values = dict(data or {})
        video_exts = values.get("video_exts", DEFAULT_VIDEO_EXTS)
        companion_exts = values.get("companion_exts", DEFAULT_COMPANION_EXTS)
        ignore_patterns = values.get("ignore_patterns", DEFAULT_IGNORE_PATTERNS)
        return cls(
            default_scan_mode=str(values.get("default_scan_mode", "incremental")),
            min_size_mb=int(values.get("min_size_mb", 50)),
            max_depth=int(values.get("max_depth", 12)),
            ignore_patterns=tuple(str(item) for item in ignore_patterns),
            follow_symlinks=bool(values.get("follow_symlinks", False)),
            hash_mode=str(values.get("hash_mode", "off")),
            video_exts=tuple(_normalize_ext(item) for item in video_exts),
            companion_exts=tuple(_normalize_ext(item) for item in companion_exts),
        )


@dataclass(frozen=True, slots=True)
class ScanResult:
    files: dict[str, FileInfo] = field(default_factory=dict)
    videos: frozenset[str] = frozenset()
    ok_dirs: frozenset[str] = frozenset()
    failed_dirs: frozenset[str] = frozenset()
    skipped_dirs: frozenset[str] = frozenset()


def _normalize_ext(value: str) -> str:
    lowered = value.casefold()
    return lowered if lowered.startswith(".") else f".{lowered}"


def _extension(path: str) -> str:
    _, _, filename = path.rpartition("/")
    if "." not in filename:
        return ""
    return "." + filename.rsplit(".", 1)[1].casefold()


def _basename(path: str) -> str:
    return path.rpartition("/")[2]


class Scanner:
    def __init__(
        self,
        adapter: MediaEndpoint,
        options: ScanOptions | None = None,
        *,
        page_size: int = 200,
    ) -> None:
        self.adapter = adapter
        self.options = options or ScanOptions()
        self.page_size = page_size
        self._video_exts = set(self.options.video_exts)
        self._companion_exts = set(self.options.companion_exts)
        self._ignore_patterns = tuple(
            pattern.casefold() for pattern in self.options.ignore_patterns if pattern
        )

    def _ignored(self, name: str) -> bool:
        lowered = name.casefold()
        return any(pattern in lowered for pattern in self._ignore_patterns)

    async def _list_all(self, path: str) -> list[FileInfo] | None:
        entries: list[FileInfo] = []
        page = 1
        while True:
            try:
                # OpenList serves ``fs/list`` from its directory cache unless
                # refreshed; files saved to the drive by other clients would
                # stay invisible. Refresh once per directory and let later
                # pages reuse the listing OpenList just cached.
                result = await self.adapter.list_dir(
                    path,
                    page=page,
                    page_size=self.page_size,
                    refresh=page == 1,
                )
            except OSError:
                return None
            entries.extend(result.entries)
            if page * self.page_size >= result.total or not result.entries:
                break
            page += 1
        return entries

    async def scan(self, root_path: str) -> ScanResult:
        files: dict[str, FileInfo] = {}
        videos: set[str] = set()
        ok_dirs: set[str] = set()
        failed_dirs: set[str] = set()
        skipped_dirs: set[str] = set()

        async def walk(path: str, depth: int) -> None:
            entries = await self._list_all(path)
            if entries is None:
                failed_dirs.add(path)
                return
            ok_dirs.add(path)

            for entry in entries:
                name = _basename(entry.path)
                if name.startswith(".") or self._ignored(name):
                    continue

                if entry.is_dir:
                    if depth < self.options.max_depth:
                        await walk(entry.path, depth + 1)
                    else:
                        skipped_dirs.add(entry.path)
                    continue

                extension = _extension(name)
                if extension in self._video_exts:
                    if entry.size < self.options.min_size_mb * 1024 * 1024:
                        continue
                    files[entry.path] = entry
                    videos.add(entry.path)
                elif extension in self._companion_exts:
                    files[entry.path] = entry

        await walk(root_path, 1)
        return ScanResult(
            files=files,
            videos=frozenset(videos),
            ok_dirs=frozenset(ok_dirs),
            failed_dirs=frozenset(failed_dirs),
            skipped_dirs=frozenset(skipped_dirs),
        )


def companion_role(path: str) -> str:
    extension = _extension(path)
    if extension in {".srt", ".ass", ".ssa"}:
        return "subtitle"
    if extension == ".nfo":
        return "nfo"
    name = _basename(path).casefold()
    if name.startswith("poster"):
        return "poster"
    if name.startswith("fanart") or "backdrop" in name:
        return "fanart"
    return "other"


def logical_path(adapter_path: str, library_root: str) -> str:
    """Strip the library root prefix from an adapter path."""
    if adapter_path == library_root:
        return "/"
    prefix = library_root.rstrip("/") + "/"
    if adapter_path.startswith(prefix):
        return "/" + adapter_path[len(prefix) :]
    return join_logical_path(adapter_path)
