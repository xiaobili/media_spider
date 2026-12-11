"""Provider protocol and immutable data transfer objects."""

from dataclasses import dataclass, field
from typing import ClassVar, Protocol

from app.domain.enums import MediaType


@dataclass(frozen=True, slots=True)
class ScrapeQuery:
    titles: tuple[str, ...]
    year: int | None
    media_type: MediaType
    episode_count: int | None = None


@dataclass(frozen=True, slots=True)
class CandidateData:
    provider: str
    provider_id: str
    title: str
    original_title: str | None
    year: int | None
    media_type: MediaType
    overview: str | None = None
    poster_url: str | None = None
    rating: float | None = None
    popularity: float | None = None


@dataclass(frozen=True, slots=True)
class PersonCredit:
    """Cast or crew member normalized for NFO generation.

    ``kind`` is the Emby actor ``type`` (Actor / GuestStar / Director /
    Writer / Producer / Creator). ``role`` is the character (cast) or job
    (crew). ``thumb_url`` is an online image URL, never a local path.
    """

    name: str
    role: str | None = None
    kind: str = "Actor"
    order: int | None = None
    thumb_url: str | None = None


@dataclass(frozen=True, slots=True)
class EpisodeMeta:
    episode: int
    title: str | None = None
    air_date: str | None = None
    season: int = 1
    kind: str = "regular"
    overview: str | None = None
    rating: float | None = None
    still_url: str | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    credits: tuple[PersonCredit, ...] = ()


@dataclass(frozen=True, slots=True)
class SeasonMetadata:
    season: int
    episodes: tuple[EpisodeMeta, ...] = ()
    title: str | None = None
    overview: str | None = None
    air_date: str | None = None
    poster_url: str | None = None
    tvdb_id: str | None = None
    tmdb_id: str | None = None
    credits: tuple[PersonCredit, ...] = ()


@dataclass(frozen=True, slots=True)
class Metadata:
    provider: str
    provider_id: str
    title: str
    original_title: str | None
    year: int | None
    overview: str | None = None
    poster_url: str | None = None
    backdrop_url: str | None = None
    genres: tuple[str, ...] = ()
    rating: float | None = None
    runtime_minutes: int | None = None
    external_ids: dict[str, str] = field(default_factory=dict)
    seasons: tuple[SeasonMetadata, ...] = ()
    original_language: str | None = None
    content_rating: str | None = None
    status: str | None = None
    release_date: str | None = None
    first_air_date: str | None = None
    last_air_date: str | None = None
    networks: tuple[str, ...] = ()
    studios: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    credits: tuple[PersonCredit, ...] = ()
    landscape_url: str | None = None
    logo_url: str | None = None


class ScrapeProvider(Protocol):
    name: ClassVar[str]
    supported_types: ClassVar[set[MediaType]]

    async def search(self, query: ScrapeQuery) -> list[CandidateData]: ...

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata: ...

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata: ...

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]: ...


PROVIDER_LIMITS: dict[str, tuple[int, float]] = {
    # name: (max concurrency, minimum seconds between requests)
    "tmdb": (4, 0.25),
    "bangumi": (1, 1.0),
}
