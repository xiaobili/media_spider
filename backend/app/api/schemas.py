"""Pydantic response/request contracts for the REST API."""

from typing import Any, Generic, Literal, TypeVar

from apscheduler.triggers.cron import CronTrigger
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ApiErrorDTO(BaseModel):
    code: str
    message: str
    detail: dict[str, Any] | None = None
    request_id: str


class HealthDTO(BaseModel):
    status: Literal["ok", "degraded"]
    version: str
    db: Literal["ok", "error"]
    migrations: Literal["current", "pending", "failed"]
    worker: Literal["idle", "running", "stopped"]
    needs_setup: bool


class UserDTO(BaseModel):
    id: str
    username: str


class AuthSessionDTO(BaseModel):
    user: UserDTO
    csrf_token: str
    expires_at: str


class MeDTO(BaseModel):
    user: UserDTO
    csrf_token: str
    expires_at: str
    needs_setup: bool


class LoginRequestDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class SetupRequestDTO(LoginRequestDTO):
    pass


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------

T = TypeVar("T")


class PageDTO(BaseModel, Generic[T]):
    items: list[T]
    page: int
    page_size: int
    total: int


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

EndpointKindLiteral = Literal["openlist", "local"]
MediaTypeLiteral = Literal["movie", "tv", "anime"]
ScanModeLiteral = Literal["incremental", "full"]
ApplyPolicyLiteral = Literal["review_all", "auto"]
HashModeLiteral = Literal["off", "changed", "all"]
MetadataTargetLiteral = Literal["source", "mirror", "both"]
UrlStrategyLiteral = Literal["direct", "resolver"]
ProviderNameLiteral = Literal["tmdb", "bangumi"]


class EndpointCapabilitiesDTO(BaseModel):
    list: bool
    stat: bool
    mkdir: bool
    rename: bool
    move: bool
    upload: bool
    write_text: bool
    delete: bool
    hash: bool
    playback_url: bool
    driver: str
    concurrency_limit: int


class EndpointDTO(BaseModel):
    id: str
    name: str
    kind: EndpointKindLiteral
    base_url: str | None
    root_path: str
    credentials_configured: bool
    enabled: bool
    capabilities: EndpointCapabilitiesDTO | None
    capabilities_checked_at: str | None
    created_at: str
    updated_at: str


class EndpointCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    kind: EndpointKindLiteral
    base_url: str | None = None
    root_path: str = "/"
    credentials: dict[str, str] | None = None
    enabled: bool = True

    @field_validator("root_path")
    @classmethod
    def _normalize_root(cls, value: str) -> str:
        return _normalized_path(value)

    @model_validator(mode="after")
    def _validate_urls(self) -> "EndpointCreateDTO":
        if self.kind == "openlist":
            if not self.base_url:
                raise ValueError("openlist endpoints require base_url")
            if not self.base_url.startswith(("http://", "https://")):
                raise ValueError("base_url must be http(s)")
        if self.kind == "local" and not self.base_url:
            raise ValueError("local endpoints require base_url (mount point)")
        return self


class EndpointUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1)
    base_url: str | None = None
    root_path: str | None = None
    credentials: dict[str, str] | None = None
    enabled: bool | None = None

    @field_validator("root_path")
    @classmethod
    def _normalize_root(cls, value: str | None) -> str | None:
        return _normalized_path(value) if value is not None else None


class EndpointTestDTO(BaseModel):
    ok: bool
    latency_ms: int | None
    capabilities: EndpointCapabilitiesDTO | None
    message: str | None


class PathEntryDTO(BaseModel):
    name: str
    path: str


class PathBrowseDTO(BaseModel):
    path: str
    parent: str | None
    entries: list[PathEntryDTO]
    page: int
    page_size: int
    total: int


class HostMkdirDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1)


class HostMkdirResultDTO(BaseModel):
    path: str


class EndpointBrowseDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: EndpointKindLiteral
    base_url: str = Field(min_length=1)
    credentials: dict[str, str] | None = None
    path: str = "/"
    page: int = Field(default=1, ge=1)
    page_size: int = Field(default=200, ge=1, le=1000)


# ---------------------------------------------------------------------------
# Libraries
# ---------------------------------------------------------------------------

DEFAULT_VIDEO_EXTS = [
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
]
DEFAULT_COMPANION_EXTS = [".srt", ".ass", ".ssa", ".nfo", ".jpg", ".jpeg", ".png"]


class ScanOptionsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    default_scan_mode: ScanModeLiteral = "incremental"
    min_size_mb: int = Field(default=50, ge=0)
    max_depth: int = Field(default=12, ge=1)
    ignore_patterns: list[str] = Field(
        default_factory=lambda: ["Sample", "Trailers", "Featurettes", "@eaDir"]
    )
    follow_symlinks: bool = False
    hash_mode: HashModeLiteral = "off"
    video_exts: list[str] = Field(default_factory=lambda: list(DEFAULT_VIDEO_EXTS))
    companion_exts: list[str] = Field(default_factory=lambda: list(DEFAULT_COMPANION_EXTS))
    nfo_style: Literal["emby_full", "kodi_minimal"] = "emby_full"


class EndpointRootDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    endpoint_id: str
    root_path: str

    @field_validator("root_path")
    @classmethod
    def _normalize_root(cls, value: str) -> str:
        return _normalized_path(value)


class StrmOptionsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata_target: MetadataTargetLiteral | None = None
    mirror: EndpointRootDTO | None = None
    strm_targets: list[EndpointRootDTO] = Field(default_factory=list)
    url_strategy: UrlStrategyLiteral = "resolver"
    content_template: str = "{{ playback_url }}\n"


class LibraryStatsDTO(BaseModel):
    item_count: int
    review_count: int
    missing_count: int
    last_run_at: str | None
    last_run_status: str | None


class LibraryScheduleDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    mode: Literal["interval", "cron"] = "interval"
    interval_minutes: int = Field(default=60, ge=1, le=10080)
    cron: str | None = None

    @model_validator(mode="after")
    def _validate_cron(self) -> "LibraryScheduleDTO":
        if self.mode == "cron":
            if not self.cron:
                raise ValueError("cron is required when mode=cron")
            try:
                CronTrigger.from_crontab(self.cron)
            except (TypeError, ValueError) as exc:
                raise ValueError("invalid cron expression") from exc
        return self


class LibraryDTO(BaseModel):
    id: str
    name: str
    endpoint_id: str
    root_path: str
    media_type: MediaTypeLiteral
    naming_template_id: str | None
    provider_priority: list[str]
    apply_policy: ApplyPolicyLiteral
    auto_threshold: int
    review_threshold: int
    write_concurrency: int
    scan_options: ScanOptionsDTO
    strm_options: StrmOptionsDTO
    schedule: LibraryScheduleDTO = Field(default_factory=LibraryScheduleDTO)
    enabled: bool
    stats: LibraryStatsDTO
    created_at: str
    updated_at: str


class LibraryCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    endpoint_id: str
    root_path: str
    media_type: MediaTypeLiteral
    naming_template_id: str | None = None
    provider_priority: list[ProviderNameLiteral] = Field(default_factory=list)
    apply_policy: ApplyPolicyLiteral = "review_all"
    auto_threshold: int = Field(default=90, ge=0, le=100)
    review_threshold: int = Field(default=60, ge=0, le=100)
    write_concurrency: int = Field(default=4, ge=1, le=16)
    scan_options: ScanOptionsDTO = Field(default_factory=ScanOptionsDTO)
    strm_options: StrmOptionsDTO = Field(default_factory=StrmOptionsDTO)
    schedule: LibraryScheduleDTO = Field(default_factory=LibraryScheduleDTO)
    enabled: bool = True

    @field_validator("root_path")
    @classmethod
    def _normalize_root(cls, value: str) -> str:
        return _normalized_path(value)

    @model_validator(mode="after")
    def _validate_thresholds(self) -> "LibraryCreateDTO":
        if self.auto_threshold < self.review_threshold:
            raise ValueError("auto_threshold must be >= review_threshold")
        return self


class LibraryUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1)
    root_path: str | None = None
    naming_template_id: str | None = None
    provider_priority: list[ProviderNameLiteral] | None = None
    apply_policy: ApplyPolicyLiteral | None = None
    auto_threshold: int | None = Field(default=None, ge=0, le=100)
    review_threshold: int | None = Field(default=None, ge=0, le=100)
    write_concurrency: int | None = Field(default=None, ge=1, le=16)
    scan_options: ScanOptionsDTO | None = None
    strm_options: StrmOptionsDTO | None = None
    schedule: LibraryScheduleDTO | None = None
    enabled: bool | None = None

    @field_validator("root_path")
    @classmethod
    def _normalize_root(cls, value: str | None) -> str | None:
        return _normalized_path(value) if value is not None else None


class LibraryTestDTO(BaseModel):
    ok: bool
    latency_ms: int | None
    message: str | None


class CacheDeleteDTO(BaseModel):
    deleted_items: int
    deleted_overrides: int


def _normalized_path(value: str) -> str:
    from app.core.paths import InvalidPathError, normalize_logical_path

    try:
        return normalize_logical_path(value)
    except InvalidPathError as exc:
        raise ValueError(str(exc)) from exc


# ---------------------------------------------------------------------------
# Runs
# ---------------------------------------------------------------------------

RunStatusLiteral = Literal[
    "queued", "running", "completed", "failed", "cancelled", "interrupted"
]
RunStageLiteral = Literal["scan", "parse", "scrape", "done"]
RunKindLiteral = Literal["identify", "rescrape"]


class RunStatsDTO(BaseModel):
    scanned: int
    processed: int
    skipped: int
    missing: int
    merged: int
    parsed: int
    matched: int
    needs_review: int
    rejected: int


class RunDTO(BaseModel):
    id: str
    library_id: str
    kind: RunKindLiteral
    scan_mode: ScanModeLiteral
    scope_item_id: str | None
    status: RunStatusLiteral
    stage: RunStageLiteral | None
    stats: RunStatsDTO
    error: str | None
    created_at: str
    started_at: str | None
    finished_at: str | None


class RunAcceptedDTO(BaseModel):
    id: str
    kind: RunKindLiteral
    status: RunStatusLiteral
    scan_mode: ScanModeLiteral
    scope_item_id: str | None
    events_url: str


class RunCancelAckDTO(BaseModel):
    id: str
    status: RunStatusLiteral


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------

ItemKindLiteral = Literal["movie", "tv", "season", "episode"]
ItemStatusLiteral = Literal[
    "discovered",
    "parsed",
    "matched",
    "planned",
    "applied",
    "needs_review",
    "rejected",
    "ignored",
    "failed",
    "missing",
]
FileRoleLiteral = Literal["video", "subtitle", "nfo", "poster", "fanart", "strm", "other"]
ChangeOpRoleLiteral = Literal[
    "video",
    "subtitle",
    "nfo",
    "poster",
    "fanart",
    "strm",
    "other",
    "movie_nfo",
    "episode_nfo",
    "tvshow_nfo",
]


class ItemMetadataDTO(BaseModel):
    title: str
    original_title: str | None
    aliases: list[str]
    year: int | None
    overview: str | None
    poster_url: str | None
    backdrop_url: str | None
    genres: list[str]
    runtime_minutes: int | None
    rating: float | None
    provider: ProviderNameLiteral
    provider_id: str
    external_ids: dict[str, str]


class CandidateDTO(BaseModel):
    id: str
    provider: ProviderNameLiteral
    provider_id: str
    score: int
    selected: bool
    title: str
    year: int | None
    overview: str | None
    poster_url: str | None
    reason: str | None


class ProviderSearchResultDTO(BaseModel):
    provider: ProviderNameLiteral
    provider_id: str
    title: str
    original_title: str | None
    year: int | None
    media_type: MediaTypeLiteral
    overview: str | None
    poster_url: str | None
    rating: float | None


class ItemFileDTO(BaseModel):
    id: str
    path: str
    role: FileRoleLiteral
    size: int | None
    mtime_ms: int | None
    hash: str | None
    last_seen_at: str
    missing_since: str | None


class ItemSummaryDTO(BaseModel):
    id: str
    library_id: str
    parent_id: str | None
    kind: ItemKindLiteral
    source_path: str
    display_path: str
    title: str | None
    year: int | None
    season: int | None
    episode_start: int | None
    episode_end: int | None
    status: ItemStatusLiteral
    confidence: int | None
    provider: ProviderNameLiteral | None
    provider_id: str | None
    poster_url: str | None = None
    matched_title: str | None = None
    original_title: str | None = None
    genres: list[str] = Field(default_factory=list)
    rating: float | None = None
    runtime_minutes: int | None = None
    season_count: int | None = None
    episode_count: int | None = None
    updated_at: str


class ItemDetailDTO(ItemSummaryDTO):
    metadata: ItemMetadataDTO | None
    children: list[ItemSummaryDTO]
    files: list[ItemFileDTO]
    candidates: list[CandidateDTO]
    created_at: str


class RunCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_id: str
    scan_mode: ScanModeLiteral = "incremental"
    scope_item_id: str | None = None


class LibraryRunCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scan_mode: ScanModeLiteral = "incremental"
    scope_item_id: str | None = None


class ItemMatchDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderNameLiteral
    provider_id: str = Field(min_length=1)


class ItemRenameDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_path: str = Field(min_length=1)


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------

LogLevelLiteral = Literal["debug", "info", "warn", "error"]


class CleanupSettingsDTO(BaseModel):
    log_retention_runs: int
    backup_retention_days: int
    backup_retention_bytes: int


class GeneralSettingsDTO(BaseModel):
    log_level: LogLevelLiteral
    tz: str
    cleanup: CleanupSettingsDTO


class ProviderConfigDTO(BaseModel):
    provider: ProviderNameLiteral
    enabled: bool
    priority: int
    credentials_configured: bool
    credentials_masked: str | None


class ProviderConfigUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider: ProviderNameLiteral
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=0)
    api_key: str | None = None
    access_token: str | None = None
    token: str | None = None


class SettingsTestDTO(BaseModel):
    ok: bool
    message: str | None = None


class NamingTemplateDTO(BaseModel):
    id: str
    name: str
    media_type: MediaTypeLiteral
    template: str
    is_default: bool


class NamingTemplateUpsertDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str | None = None
    name: str = Field(min_length=1)
    media_type: MediaTypeLiteral
    template: str = Field(min_length=1)
    is_default: bool = False


class EmbyLibraryMappingDTO(BaseModel):
    library_id: str
    emby_library: str
    emby_item_id: str | None


class EmbyPathMappingDTO(BaseModel):
    """Translate a MediaSpider path prefix into Jellyfin's mount prefix."""

    model_config = ConfigDict(extra="forbid")

    source_prefix: str = Field(min_length=1)
    target_prefix: str = Field(min_length=1)

    @field_validator("source_prefix", "target_prefix")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        stripped = value.rstrip("/")
        return stripped or "/"


class EmbySettingsDTO(BaseModel):
    base_url: str | None
    api_key_configured: bool
    api_key_masked: str | None
    library_mappings: list[EmbyLibraryMappingDTO]
    path_mappings: list[EmbyPathMappingDTO]


class EmbySettingsUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str | None = None
    # Empty string keeps the stored key; null clears it; omitted leaves it alone.
    api_key: str | None = ""
    library_mappings: list[EmbyLibraryMappingDTO] | None = None
    path_mappings: list[EmbyPathMappingDTO] | None = None

    @field_validator("base_url")
    @classmethod
    def _validate_base_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return value.rstrip("/")


class NotificationSettingsDTO(BaseModel):
    webhook_url: str | None
    enabled: bool
    configured: bool


class NotificationSettingsUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    webhook_url: str | None = None
    enabled: bool | None = None

    @field_validator("webhook_url")
    @classmethod
    def _validate_webhook_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip().rstrip("/")
        if not value.startswith(("http://", "https://")):
            raise ValueError("webhook_url must start with http:// or https://")
        return value


class SettingsDTO(BaseModel):
    general: GeneralSettingsDTO
    providers: list[ProviderConfigDTO]
    templates: list[NamingTemplateDTO]
    emby: EmbySettingsDTO
    notifications: NotificationSettingsDTO | None = None


# ---------------------------------------------------------------------------
# Change sets
# ---------------------------------------------------------------------------

ChangeSetStatusLiteral = Literal[
    "planned", "applying", "partially_applied", "applied", "undone", "failed"
]
ChangeOpStatusLiteral = Literal[
    "pending", "running", "applied", "failed", "skipped", "undone"
]
ChangeOpKindLiteral = Literal["mkdir", "rename", "move", "upload", "write_text"]
ChangeOpGateLiteral = Literal["auto", "review", "suspect"]


class ChangeSetStatsDTO(BaseModel):
    selected: int
    items: int
    ops: int
    skipped_noop: int
    auto: int
    review: int


class ChangeOpDTO(BaseModel):
    id: str
    item_id: str | None
    kind: ChangeOpKindLiteral
    role: ChangeOpRoleLiteral | None
    source_path: str | None
    target_path: str | None
    confidence: int | None
    gate: ChangeOpGateLiteral | None = None
    reason: str | None
    status: ChangeOpStatusLiteral
    error: str | None
    applied_at: str | None


class ChangeSetSummaryDTO(BaseModel):
    id: str
    library_id: str
    status: ChangeSetStatusLiteral
    policy: ApplyPolicyLiteral
    stats: ChangeSetStatsDTO
    created_at: str
    applied_at: str | None
    undone_at: str | None


class ChangeSetDTO(ChangeSetSummaryDTO):
    operations: list[ChangeOpDTO]
    items: list[ItemSummaryDTO] = Field(default_factory=list)


class ChangeSetAckDTO(BaseModel):
    id: str
    status: Literal["applying", "undoing"]


class ItemHistoryEntryDTO(BaseModel):
    changeset: ChangeSetSummaryDTO
    operations: list[ChangeOpDTO]


class ItemHistoryDTO(BaseModel):
    items: list[ItemSummaryDTO]
    entries: list[ItemHistoryEntryDTO]


class ChangeSetCreateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    library_id: str
    item_ids: list[str] | None = None


class ChangeSetActionsDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    op_ids: list[str] | None = None


class ChangeOpUpdateDTO(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_path: str | None = None
    enabled: bool | None = None
