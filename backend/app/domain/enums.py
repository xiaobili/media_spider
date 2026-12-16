"""Domain enumerations shared by models, services and API schemas."""

from enum import StrEnum


class MediaType(StrEnum):
    MOVIE = "movie"
    TV = "tv"
    ANIME = "anime"


class ItemKind(StrEnum):
    MOVIE = "movie"
    TV = "tv"
    SEASON = "season"
    EPISODE = "episode"


class ItemStatus(StrEnum):
    DISCOVERED = "discovered"
    PARSED = "parsed"
    MATCHED = "matched"
    PLANNED = "planned"
    APPLIED = "applied"
    NEEDS_REVIEW = "needs_review"
    REJECTED = "rejected"
    IGNORED = "ignored"
    FAILED = "failed"
    MISSING = "missing"


class RunKind(StrEnum):
    IDENTIFY = "identify"
    RESCRAPE = "rescrape"


class ScanMode(StrEnum):
    INCREMENTAL = "incremental"
    FULL = "full"


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class RunStage(StrEnum):
    SCAN = "scan"
    PARSE = "parse"
    SCRAPE = "scrape"
    DONE = "done"


class ChangeSetStatus(StrEnum):
    PLANNED = "planned"
    APPLYING = "applying"
    PARTIALLY_APPLIED = "partially_applied"
    APPLIED = "applied"
    UNDONE = "undone"
    FAILED = "failed"


class OpKind(StrEnum):
    MKDIR = "mkdir"
    RENAME = "rename"
    MOVE = "move"
    UPLOAD = "upload"
    WRITE_TEXT = "write_text"


class OpStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    APPLIED = "applied"
    FAILED = "failed"
    SKIPPED = "skipped"
    UNDONE = "undone"


class FileRole(StrEnum):
    VIDEO = "video"
    SUBTITLE = "subtitle"
    NFO = "nfo"
    POSTER = "poster"
    FANART = "fanart"
    STRM = "strm"
    OTHER = "other"


class ApplyPolicy(StrEnum):
    REVIEW_ALL = "review_all"
    AUTO = "auto"


class EndpointKind(StrEnum):
    OPENLIST = "openlist"
    LOCAL = "local"


class ProviderName(StrEnum):
    TMDB = "tmdb"
    BANGUMI = "bangumi"


class ProviderCacheKind(StrEnum):
    SEARCH_MOVIE = "search_movie"
    SEARCH_TV = "search_tv"
    SEARCH_ANIME = "search_anime"
    DETAIL_MOVIE = "detail_movie"
    DETAIL_TV = "detail_tv"
    DETAIL_ANIME = "detail_anime"
    SEASON = "season"
    EPISODES = "episodes"


class EpisodeKind(StrEnum):
    REGULAR = "regular"
    SPECIAL = "special"
    OVA = "ova"
    OAD = "oad"
    OP = "op"
    ED = "ed"


class Layout(StrEnum):
    MOVIE = "movie"
    TV_FLAT = "tv_flat"
    TV_SEASON = "tv_season"
    ANIME_RELEASE = "anime_release"


class HashMode(StrEnum):
    OFF = "off"
    CHANGED = "changed"
    ALL = "all"
