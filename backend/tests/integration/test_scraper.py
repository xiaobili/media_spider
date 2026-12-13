from pathlib import Path
from typing import Any

import pytest
from app.core.errors import ErrorCode, ProviderError
from app.db.models import Candidate, Endpoint, Library, MediaItem, Override, Setting
from app.db.session import Database
from app.domain.enums import ItemStatus, MediaType
from app.pipeline.scraper import Scraper, override_fingerprint
from app.providers.base import (
    CandidateData,
    EpisodeMeta,
    Metadata,
    PersonCredit,
    ScrapeQuery,
    SeasonMetadata,
)
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError


@pytest.fixture
async def database(tmp_path: Path) -> Database:
    database = Database(f"sqlite+aiosqlite:///{tmp_path / 'scraper.db'}")
    await database.create_all()
    yield database
    await database.dispose()


class FakeProvider:
    def __init__(
        self,
        name: str,
        *,
        candidates: list[CandidateData] | None = None,
        metadata: Metadata | None = None,
        seasons: dict[int, SeasonMetadata] | None = None,
        search_error: ProviderError | None = None,
        fetch_error: ProviderError | None = None,
    ) -> None:
        self.name = name
        self.supported_types = {MediaType.MOVIE, MediaType.TV, MediaType.ANIME}
        self.candidates = candidates or []
        self.metadata = metadata
        self.seasons = seasons or {}
        self.search_error = search_error
        self.fetch_error = fetch_error
        self.searches: list[ScrapeQuery] = []
        self.fetched: list[tuple[str, MediaType]] = []

    async def search(self, query: ScrapeQuery) -> list[CandidateData]:
        self.searches.append(query)
        if self.search_error is not None:
            raise self.search_error
        return list(self.candidates)

    async def fetch(self, provider_id: str, media_type: MediaType) -> Metadata:
        self.fetched.append((provider_id, media_type))
        if self.fetch_error is not None:
            raise self.fetch_error
        assert self.metadata is not None
        return self.metadata

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        return self.seasons.get(season, SeasonMetadata(season=season))

    async def fetch_episodes(self, provider_id: str) -> list[EpisodeMeta]:
        return []


def candidate(
    *, title: str = "泥面人", year: int | None = 2026, media_type: MediaType = MediaType.MOVIE
) -> CandidateData:
    return CandidateData(
        provider="tmdb",
        provider_id="1",
        title=title,
        original_title=None,
        year=year,
        media_type=media_type,
        rating=9.0,
    )


def metadata(
    *,
    provider: str = "tmdb",
    provider_id: str = "1",
    title: str = "泥面人",
    year: int | None = 2026,
    seasons: tuple[SeasonMetadata, ...] = (),
) -> Metadata:
    return Metadata(
        provider=provider,
        provider_id=provider_id,
        title=title,
        original_title=None,
        year=year,
        overview="overview",
        poster_url="https://img/poster.jpg",
        genres=("剧情",),
        rating=8.0,
        seasons=seasons,
    )


async def seed_library(
    database: Database, *, media_type: str = "movie"
) -> tuple[Library, str]:
    async with database.session_factory() as db:
        endpoint = Endpoint(name="local", kind="local", base_url="/media", root_path="/")
        db.add(endpoint)
        await db.flush()
        library = Library(
            name="lib",
            endpoint_id=endpoint.id,
            root_path="/Media",
            media_type=media_type,
            provider_priority_json=["tmdb"],
        )
        db.add(library)
        await db.commit()
        return library, endpoint.id


async def add_item(
    database: Database,
    library_id: str,
    *,
    kind: str,
    path: str,
    title: str | None,
    year: int | None = None,
    season: int | None = None,
    episode: int | None = None,
    parent_id: str | None = None,
) -> MediaItem:
    async with database.session_factory() as db:
        item = MediaItem(
            library_id=library_id,
            parent_id=parent_id,
            kind=kind,
            source_path=path,
            parsed_title=title,
            year=year,
            season=season,
            episode_start=episode,
            episode_end=episode,
            status="parsed",
        )
        db.add(item)
        await db.commit()
        return item


async def scrape(database: Database, item_id: str, library: Library, providers: dict[str, Any]):
    async with database.session_factory() as db:
        item = await db.get(MediaItem, item_id)
        assert item is not None
        outcome = await Scraper(db, providers).scrape_item(item, library)
        await db.commit()
        return outcome


async def test_movie_match_persists_candidate_and_metadata(
    database: Database,
) -> None:
    library, _ = await seed_library(database)
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    provider = FakeProvider("tmdb", candidates=[candidate()], metadata=metadata())

    outcome = await scrape(database, item.id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.MATCHED
    assert outcome.confidence == 94
    async with database.session_factory() as db:
        stored = await db.get(MediaItem, item.id)
        assert stored is not None
        assert stored.status == "matched"
        assert stored.match_provider == "tmdb"
        assert stored.match_id == "1"
        assert stored.metadata_json["title"] == "泥面人"
        candidates = list(
            await db.scalars(select(Candidate).where(Candidate.item_id == item.id))
        )
    assert len(candidates) == 1
    assert candidates[0].selected is True
    assert candidates[0].score == 94


async def test_low_confidence_goes_to_review(database: Database) -> None:
    library, _ = await seed_library(database)
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    provider = FakeProvider(
        "tmdb",
        candidates=[candidate(title="完全不同的电影", year=1990)],
        metadata=metadata(title="完全不同的电影", year=1990),
    )

    outcome = await scrape(database, item.id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.NEEDS_REVIEW
    assert outcome.confidence < 60
    async with database.session_factory() as db:
        stored = await db.get(MediaItem, item.id)
        assert stored is not None and stored.status == "needs_review"
        assert stored.metadata_json["title"] == "完全不同的电影"


async def test_provider_priority_breaks_ties(database: Database) -> None:
    library, _ = await seed_library(database)
    async with database.session_factory() as db:
        stored = await db.get(Library, library.id)
        assert stored is not None
        stored.provider_priority_json = ["bangumi", "tmdb"]
        await db.commit()
    library.provider_priority_json = ["bangumi", "tmdb"]
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    tmdb = FakeProvider(
        "tmdb",
        candidates=[candidate()],
        metadata=metadata(provider="tmdb", provider_id="1"),
    )
    bangumi = FakeProvider(
        "bangumi",
        candidates=[candidate()],
        metadata=metadata(provider="bangumi", provider_id="2"),
    )

    outcome = await scrape(
        database, item.id, library, {"tmdb": tmdb, "bangumi": bangumi}
    )

    assert outcome.status is ItemStatus.MATCHED
    assert outcome.provider == "bangumi"
    assert len(tmdb.searches) == 1 and len(bangumi.searches) == 1


async def test_provider_failure_falls_back_to_next(database: Database) -> None:
    library, _ = await seed_library(database)
    library.provider_priority_json = ["tmdb", "bangumi"]
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    failing = FakeProvider(
        "tmdb",
        search_error=ProviderError("down", code=ErrorCode.PROVIDER_UNAVAILABLE),
    )
    bangumi = FakeProvider(
        "bangumi",
        candidates=[candidate()],
        metadata=metadata(provider="bangumi", provider_id="2"),
    )

    outcome = await scrape(
        database, item.id, library, {"tmdb": failing, "bangumi": bangumi}
    )

    assert outcome.status is ItemStatus.MATCHED
    assert outcome.provider == "bangumi"


async def test_no_providers_marks_review_without_crashing(database: Database) -> None:
    library, _ = await seed_library(database)
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )

    outcome = await scrape(database, item.id, library, {})

    assert outcome.status is ItemStatus.NEEDS_REVIEW
    assert outcome.message is not None and "未配置" in outcome.message


async def test_no_candidates_marks_review(database: Database) -> None:
    library, _ = await seed_library(database)
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    provider = FakeProvider("tmdb", candidates=[])

    outcome = await scrape(database, item.id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.NEEDS_REVIEW
    assert outcome.message == "无匹配候选"


async def test_tv_metadata_distributes_episode_titles(database: Database) -> None:
    library, _ = await seed_library(database, media_type="tv")
    async with database.session_factory() as db:
        stored = await db.get(Library, library.id)
        assert stored is not None
        stored.provider_priority_json = ["tmdb"]
        library.provider_priority_json = ["tmdb"]
        db.add(
            MediaItem(
                library_id=library.id,
                kind="tv",
                source_path="/Show",
                parsed_title="Show",
                year=2023,
                status="parsed",
            )
        )
        await db.commit()
    async with database.session_factory() as db:
        show = await db.scalar(
            select(MediaItem).where(
                MediaItem.library_id == library.id, MediaItem.kind == "tv"
            )
        )
        assert show is not None
        season = MediaItem(
            library_id=library.id,
            parent_id=show.id,
            kind="season",
            source_path="/Show/Season 01",
            season=1,
            status="parsed",
        )
        db.add(season)
        await db.flush()
        for number in (1, 2):
            db.add(
                MediaItem(
                    library_id=library.id,
                    parent_id=season.id,
                    kind="episode",
                    source_path=f"/Show/Season 01/e0{number}.mkv",
                    season=1,
                    episode_start=number,
                    episode_end=number,
                    status="parsed",
                )
            )
        await db.commit()
        show_id = show.id

    provider = FakeProvider(
        "tmdb",
        candidates=[candidate(title="Show", year=2023, media_type=MediaType.TV)],
        metadata=metadata(title="Show", year=2023),
        seasons={
            1: SeasonMetadata(
                season=1,
                title="第 1 季",
                overview="季简介",
                air_date="2008-01-19",
                poster_url="https://img/season.jpg",
                tmdb_id="3572",
                episodes=(
                    EpisodeMeta(
                        episode=1,
                        title="第一集",
                        overview="集简介",
                        rating=8.5,
                        still_url="https://img/still.jpg",
                        external_ids={"tmdb": "62085"},
                        credits=(
                            PersonCredit(
                                name="导演",
                                kind="Director",
                                role="Director",
                                thumb_url="https://img/vince.jpg",
                            ),
                            PersonCredit(
                                name="客串",
                                kind="GuestStar",
                                role="Jock",
                                order=500,
                            ),
                        ),
                    ),
                    EpisodeMeta(episode=2, title="第二集"),
                ),
            )
        },
    )

    outcome = await scrape(database, show_id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.MATCHED
    async with database.session_factory() as db:
        episodes = list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library.id, MediaItem.kind == "episode"
                )
            )
        )
        season = await db.scalar(
            select(MediaItem).where(
                MediaItem.library_id == library.id, MediaItem.kind == "season"
            )
        )
        titles = {item.episode_start: item.parsed_title for item in episodes}
        first = next(item for item in episodes if item.episode_start == 1)
        first_metadata = first.metadata_json
        season_metadata = season.metadata_json if season is not None else None
        candidates = await db.scalar(
            select(func.count()).select_from(Candidate).where(Candidate.item_id == show_id)
        )
    assert titles == {1: "第一集", 2: "第二集"}
    assert candidates == 1
    assert first_metadata["overview"] == "集简介"
    assert first_metadata["rating"] == 8.5
    assert first_metadata["still_url"] == "https://img/still.jpg"
    assert first_metadata["external_ids"] == {"tmdb": "62085"}
    assert [credit["kind"] for credit in first_metadata["credits"]] == [
        "Director",
        "GuestStar",
    ]
    assert season_metadata is not None
    assert season_metadata["title"] == "第 1 季"
    assert season_metadata["overview"] == "季简介"
    assert season_metadata["poster_url"] == "https://img/season.jpg"
    assert season_metadata["tmdb_id"] == "3572"


async def test_tv_metadata_falls_back_to_single_provider_season(
    database: Database,
) -> None:
    """A source-labelled "Season 04" must still get titles from a one-season show.

    Sites often number a single-season release as "Season 04" (or similar).
    The provider then has no season 4, and season metadata lookups fail unless
    we fall back to the only regular season it does expose.
    """
    library, _ = await seed_library(database, media_type="tv")
    async with database.session_factory() as db:
        stored = await db.get(Library, library.id)
        assert stored is not None
        stored.provider_priority_json = ["tmdb"]
        library.provider_priority_json = ["tmdb"]
        show = MediaItem(
            library_id=library.id,
            kind="tv",
            source_path="/Show",
            parsed_title="Show",
            year=2023,
            status="parsed",
        )
        db.add(show)
        await db.flush()
        season = MediaItem(
            library_id=library.id,
            parent_id=show.id,
            kind="season",
            source_path="/Show/Season 04",
            season=4,
            status="parsed",
        )
        db.add(season)
        await db.flush()
        for number in (1, 2):
            db.add(
                MediaItem(
                    library_id=library.id,
                    parent_id=season.id,
                    kind="episode",
                    source_path=f"/Show/Season 04/e0{number}.mkv",
                    season=4,
                    episode_start=number,
                    episode_end=number,
                    status="parsed",
                )
            )
        await db.commit()
        show_id = show.id

    provider = FakeProvider(
        "tmdb",
        candidates=[candidate(title="Show", year=2023, media_type=MediaType.TV)],
        metadata=metadata(
            title="Show",
            year=2023,
            seasons=(SeasonMetadata(season=1, title="第 1 季"),),
        ),
        seasons={
            1: SeasonMetadata(
                season=1,
                title="第 1 季",
                episodes=(
                    EpisodeMeta(episode=1, title="第一集"),
                    EpisodeMeta(episode=2, title="第二集"),
                ),
            )
        },
    )

    outcome = await scrape(database, show_id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.MATCHED
    async with database.session_factory() as db:
        episodes = list(
            await db.scalars(
                select(MediaItem).where(
                    MediaItem.library_id == library.id, MediaItem.kind == "episode"
                )
            )
        )
        season = await db.scalar(
            select(MediaItem).where(
                MediaItem.library_id == library.id, MediaItem.kind == "season"
            )
        )
    assert {item.episode_start: item.parsed_title for item in episodes} == {
        1: "第一集",
        2: "第二集",
    }
    assert all(item.metadata_json["title"] for item in episodes)
    assert season is not None
    assert season.metadata_json["title"] == "第 1 季"


async def test_override_skips_search(database: Database) -> None:
    library, _ = await seed_library(database)
    item = await add_item(
        database, library.id, kind="movie", path="/泥面人", title="泥面人", year=2026
    )
    fingerprint = override_fingerprint(
        library.id, MediaType.MOVIE, "泥面人", 2026, None
    )
    async with database.session_factory() as db:
        db.add(
            Override(
                library_id=library.id,
                fingerprint=fingerprint,
                provider="tmdb",
                provider_id="99",
            )
        )
        await db.commit()
    provider = FakeProvider("tmdb", metadata=metadata(provider_id="99"))

    outcome = await scrape(database, item.id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.MATCHED
    assert outcome.confidence == 100
    assert provider.searches == []
    assert provider.fetched == [("99", MediaType.MOVIE)]


async def test_type_mismatch_candidate_is_skipped(database: Database) -> None:
    library, _ = await seed_library(database, media_type="tv")
    item = await add_item(
        database, library.id, kind="tv", path="/Show", title="Show", year=2023
    )
    provider = FakeProvider(
        "tmdb",
        candidates=[candidate(title="Show", year=2023, media_type=MediaType.MOVIE)],
    )

    outcome = await scrape(database, item.id, library, {"tmdb": provider})

    assert outcome.status is ItemStatus.NEEDS_REVIEW
    assert outcome.message == "无匹配候选"


class LockProbeProvider(FakeProvider):
    def __init__(self, database: Database, **kwargs: Any) -> None:
        super().__init__("tmdb", **kwargs)
        self.probe_database = database
        self.lock_errors: list[str] = []

    async def fetch_season(self, provider_id: str, season: int) -> SeasonMetadata:
        # While the provider call is in flight, an unrelated writer must be able
        # to commit. Otherwise ApplyManager commits hit "database is locked"
        # when a scheduled run scrapes at the same time.
        try:
            async with self.probe_database.session_factory() as db:
                probe = await db.get(Setting, "lock-probe")
                assert probe is not None
                probe.value_json = {"season": season}
                await db.commit()
        except OperationalError as exc:
            self.lock_errors.append(str(exc))
        return SeasonMetadata(
            season=season,
            episodes=(EpisodeMeta(episode=1, title="Pilot", season=season),),
        )


async def test_scrape_does_not_hold_write_lock_across_provider_calls(
    database: Database,
) -> None:
    library, _ = await seed_library(database, media_type="tv")
    show = await add_item(
        database, library.id, kind="tv", path="/Show", title="Show", year=2023
    )
    season = await add_item(
        database,
        library.id,
        kind="season",
        path="/Show/Season 1",
        title=None,
        season=1,
        parent_id=show.id,
    )
    await add_item(
        database,
        library.id,
        kind="episode",
        path="/Show/Season 1/e01.mkv",
        title=None,
        season=1,
        episode=1,
        parent_id=season.id,
    )
    async with database.session_factory() as db:
        db.add(Setting(key="lock-probe", value_json={}))
        await db.commit()

    probe_database = Database(
        f"sqlite+aiosqlite:///{database.engine.url.database}", busy_timeout_ms=100
    )
    provider = LockProbeProvider(
        probe_database,
        candidates=[candidate(title="Show", year=2023, media_type=MediaType.TV)],
        metadata=metadata(title="Show", year=2023),
    )
    try:
        outcome = await scrape(database, show.id, library, {"tmdb": provider})
    finally:
        await probe_database.dispose()

    assert outcome.status is ItemStatus.MATCHED
    assert provider.lock_errors == []
