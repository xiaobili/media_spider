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
class EpisodeMeta:
    episode: int
    title: str | None = None
    air_date: str | None = None
    season: int = 1
    kind: str = "regular"


@dataclass(frozen=True, slots=True)
class SeasonMetadata:
    season: int
    episodes: tuple[EpisodeMeta, ...] = ()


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
