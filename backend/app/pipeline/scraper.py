"""Unit-level scraping: search, score, select, fetch and persist."""

import hashlib
import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError, ProviderError
from app.db.models import Candidate, Library, MediaFile, MediaItem, Override
from app.domain.enums import ItemKind, ItemStatus, MediaType
from app.domain.scoring import ScoreFeatures, compute_score, normalize_title
from app.providers.base import (
    CandidateData,
    Metadata,
    ScrapeProvider,
    ScrapeQuery,
    SeasonMetadata,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ScrapeOutcome:
    status: ItemStatus
    confidence: int
    provider: str | None
    provider_id: str | None
    candidate_count: int
    message: str | None = None


def override_fingerprint(
    library_id: str,
    media_type: MediaType,
    title: str,
    year: int | None,
    size_bytes: int | None = None,
) -> str:
    parts = [library_id, media_type.value, normalize_title(title), str(year or "")]
    if media_type == MediaType.MOVIE:
        parts.append(str((size_bytes or 0) // (100 * 1024 * 1024)))
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _default_priority(media_type: MediaType) -> list[str]:
    if media_type == MediaType.ANIME:
        return ["bangumi", "tmdb"]
    return ["tmdb", "bangumi"]


def _candidate_titles(candidate: CandidateData) -> list[str]:
    titles = [candidate.title]
    if candidate.original_title:
        titles.append(candidate.original_title)
    return titles


def _credits_payload(credits: Sequence[Any]) -> list[dict[str, Any]]:
    payload: list[dict[str, Any]] = []
    for credit in credits:
        payload.append(
            {
                "name": credit.name,
                "role": credit.role,
                "kind": credit.kind,
                "order": credit.order,
                "thumb": credit.thumb_url,
            }
        )
    return payload


def _season_candidates(
    local_number: int, provider_seasons: Sequence[SeasonMetadata]
) -> list[int]:
    """Provider season numbers to try for a local season number.

    Source releases often label a single-season show as "Season 04" (or any
    other number). When the provider has no such season, fall back to its only
    regular season, which is the only unambiguous mapping. Multi-season shows
    with mismatched numbering stay untouched so we never guess between them.
    """
    provider_numbers = {season.season for season in provider_seasons}
    if not provider_numbers or local_number in provider_numbers:
        return [local_number]
    if local_number > 0:
        regular = sorted(number for number in provider_numbers if number > 0)
        if len(regular) == 1:
            return [local_number, regular[0]]
    return [local_number]


def _metadata_payload(
    metadata: Metadata, parsed_title: str | None, aliases: list[str] | None = None
) -> dict[str, Any]:
    extra_aliases = list(aliases or [])
    if parsed_title and parsed_title != metadata.title and parsed_title not in extra_aliases:
        extra_aliases.append(parsed_title)
    return {
        "title": metadata.title,
        "original_title": metadata.original_title,
        "aliases": extra_aliases,
        "year": metadata.year,
        "overview": metadata.overview,
        "poster_url": metadata.poster_url,
        "backdrop_url": metadata.backdrop_url,
        "genres": list(metadata.genres),
        "runtime_minutes": metadata.runtime_minutes,
        "rating": metadata.rating,
        "provider": metadata.provider,
        "provider_id": metadata.provider_id,
        "external_ids": dict(metadata.external_ids),
        "original_language": metadata.original_language,
        "content_rating": metadata.content_rating,
        "status": metadata.status,
        "release_date": metadata.release_date,
        "first_air_date": metadata.first_air_date,
        "last_air_date": metadata.last_air_date,
        "networks": list(metadata.networks),
        "studios": list(metadata.studios),
        "keywords": list(metadata.keywords),
        "credits": _credits_payload(metadata.credits),
        "landscape_url": metadata.landscape_url,
        "logo_url": metadata.logo_url,
    }


def _candidate_payload(candidate: CandidateData) -> dict[str, Any]:
    return {
        "title": candidate.title,
        "original_title": candidate.original_title,
        "year": candidate.year,
        "media_type": candidate.media_type.value,
        "overview": candidate.overview,
        "poster_url": candidate.poster_url,
        "rating": candidate.rating,
        "popularity": candidate.popularity,
    }


@dataclass(slots=True)
class _Scored:
    score: int
    priority: int
    provider_name: str
    candidate: CandidateData
    features: ScoreFeatures
    provider: ScrapeProvider


class Scraper:
    def __init__(self, db: AsyncSession, providers: Mapping[str, ScrapeProvider]) -> None:
        self.db = db
        self.providers = providers

    async def scrape_item(self, item: MediaItem, library: Library) -> ScrapeOutcome:
        if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
            return ScrapeOutcome(
                status=ItemStatus(item.status),
                confidence=item.confidence or 0,
                provider=item.match_provider,
                provider_id=item.match_id,
                candidate_count=0,
                message="only movie/tv items are scraped",
            )

        media_type = (
            MediaType.MOVIE if item.kind == ItemKind.MOVIE.value else MediaType(library.media_type)
        )
        titles = await self._local_titles(item)
        episode_count = await self._local_episode_count(item)
        priority = list(library.provider_priority_json or []) or _default_priority(media_type)

        override = await self._lookup_override(item, library, media_type, titles)
        if override is not None:
            provider = self.providers.get(override.provider)
            if provider is None:
                return await self._needs_review(
                    item, f"{override.provider} 未配置", candidate_count=0
                )
            try:
                override_metadata = await provider.fetch(override.provider_id, media_type)
            except ProviderError as exc:
                return await self._needs_review(
                    item, f"{override.provider}: {exc.message}", candidate_count=0
                )
            return await self._apply_match(
                item=item,
                metadata=override_metadata,
                provider=provider,
                media_type=media_type,
                confidence=100,
                scored=[],
                selected=None,
            )

        query = ScrapeQuery(
            titles=tuple(titles),
            year=item.year,
            media_type=media_type,
            episode_count=episode_count,
        )

        scored: list[_Scored] = []
        errors: list[str] = []
        for index, name in enumerate(dict.fromkeys(priority)):
            provider = self.providers.get(name)
            if provider is None:
                errors.append(f"{name} 未配置")
                continue
            if media_type not in provider.supported_types:
                continue
            try:
                candidates = await provider.search(query)
            except ProviderError as exc:
                errors.append(f"{name}: {exc.message}")
                continue
            for candidate in candidates:
                features = compute_score(
                    local_titles=titles,
                    candidate_titles=_candidate_titles(candidate),
                    local_year=item.year,
                    candidate_year=candidate.year,
                    local_media_type=media_type,
                    candidate_media_type=candidate.media_type,
                    local_episode_count=episode_count,
                    candidate_episode_count=None,
                    popularity_rating=candidate.rating,
                )
                if features.reason == "type mismatch":
                    continue
                scored.append(
                    _Scored(
                        score=features.score,
                        priority=index,
                        provider_name=name,
                        candidate=candidate,
                        features=features,
                        provider=provider,
                    )
                )

        if not scored:
            message = "; ".join(errors) if errors else "无匹配候选"
            return await self._needs_review(item, message, candidate_count=0)

        scored.sort(key=lambda entry: (-entry.score, entry.priority))

        selected: _Scored | None = None
        metadata: Metadata | None = None
        remaining = list(scored)
        while remaining:
            candidate_entry = remaining.pop(0)
            try:
                metadata = await candidate_entry.provider.fetch(
                    candidate_entry.candidate.provider_id, media_type
                )
            except ProviderError as exc:
                errors.append(f"{candidate_entry.provider_name}: {exc.message}")
                continue
            selected = candidate_entry
            break

        if selected is None or metadata is None:
            return await self._needs_review(
                item, "; ".join(errors) or "Provider 详情获取失败", candidate_count=len(scored)
            )

        outcome = await self._apply_match(
            item=item,
            metadata=metadata,
            provider=selected.provider,
            media_type=media_type,
            confidence=selected.score,
            scored=scored,
            selected=selected,
        )
        if selected.score < library.review_threshold:
            item.status = ItemStatus.NEEDS_REVIEW.value
            return ScrapeOutcome(
                status=ItemStatus.NEEDS_REVIEW,
                confidence=selected.score,
                provider=metadata.provider,
                provider_id=metadata.provider_id,
                candidate_count=len(scored),
                message="低置信度，需要人工审核",
            )
        return outcome

    async def _local_titles(self, item: MediaItem) -> list[str]:
        titles: list[str] = []
        if item.parsed_title:
            titles.append(item.parsed_title)
        metadata = item.metadata_json or {}
        original = metadata.get("original_title")
        if isinstance(original, str) and original:
            titles.append(original)
        aliases = metadata.get("aliases")
        if isinstance(aliases, list):
            titles.extend(alias for alias in aliases if isinstance(alias, str))
        if not titles:
            titles.append(item.source_path.rstrip("/").rsplit("/", 1)[-1])
        return list(dict.fromkeys(titles))

    async def _local_episode_count(self, item: MediaItem) -> int | None:
        if item.kind != ItemKind.TV.value:
            return None
        seasons = (
            await self.db.scalars(
                select(MediaItem).where(
                    MediaItem.parent_id == item.id, MediaItem.kind == ItemKind.SEASON.value
                )
            )
        ).all()
        parents = [item.id, *[season.id for season in seasons]]
        count = await self.db.scalar(
            select(func.count())
            .select_from(MediaItem)
            .where(
                MediaItem.kind == ItemKind.EPISODE.value,
                MediaItem.parent_id.in_(parents),
            )
        )
        return int(count or 0) or None

    async def _video_size(self, item: MediaItem) -> int | None:
        return await self.db.scalar(
            select(func.max(MediaFile.size))
            .where(MediaFile.item_id == item.id, MediaFile.role == "video")
        )

    async def _lookup_override(
        self, item: MediaItem, library: Library, media_type: MediaType, titles: list[str]
    ) -> Override | None:
        size_bytes = await self._video_size(item) if media_type == MediaType.MOVIE else None
        fingerprint = override_fingerprint(
            library.id, media_type, titles[0], item.year, size_bytes
        )
        return await self.db.scalar(
            select(Override).where(
                Override.library_id == library.id, Override.fingerprint == fingerprint
            )
        )

    async def manual_match(
        self, item: MediaItem, library: Library, provider_name: str, provider_id: str
    ) -> None:
        if item.kind not in (ItemKind.MOVIE.value, ItemKind.TV.value):
            raise NotFoundError("只能对 movie / tv 条目人工匹配")
        provider = self.providers.get(provider_name)
        if provider is None:
            raise NotFoundError("Provider 未配置")
        media_type = (
            MediaType.MOVIE if item.kind == ItemKind.MOVIE.value else MediaType(library.media_type)
        )
        metadata = await provider.fetch(provider_id, media_type)
        await self._apply_match(
            item=item,
            metadata=metadata,
            provider=provider,
            media_type=media_type,
            confidence=100,
            scored=[],
            selected=None,
        )
        titles = await self._local_titles(item)
        size_bytes = await self._video_size(item) if media_type == MediaType.MOVIE else None
        fingerprint = override_fingerprint(
            library.id, media_type, titles[0], item.year or metadata.year, size_bytes
        )
        override = await self.db.scalar(
            select(Override).where(
                Override.library_id == library.id, Override.fingerprint == fingerprint
            )
        )
        if override is None:
            self.db.add(
                Override(
                    library_id=library.id,
                    fingerprint=fingerprint,
                    provider=metadata.provider,
                    provider_id=metadata.provider_id,
                    payload_json=item.metadata_json,
                )
            )
        else:
            override.provider = metadata.provider
            override.provider_id = metadata.provider_id
            override.payload_json = item.metadata_json
        await self.db.flush()

    async def _needs_review(
        self, item: MediaItem, message: str, *, candidate_count: int
    ) -> ScrapeOutcome:
        item.status = ItemStatus.NEEDS_REVIEW.value
        item.confidence = 0
        item.match_provider = None
        item.match_id = None
        return ScrapeOutcome(
            status=ItemStatus.NEEDS_REVIEW,
            confidence=0,
            provider=None,
            provider_id=None,
            candidate_count=candidate_count,
            message=message,
        )

    async def _apply_match(
        self,
        *,
        item: MediaItem,
        metadata: Metadata,
        provider: ScrapeProvider,
        media_type: MediaType,
        confidence: int,
        scored: list[_Scored],
        selected: _Scored | None,
    ) -> ScrapeOutcome:
        # Provider calls (season detail) happen before the first write. SQLite
        # allows a single writer, so holding a write transaction across HTTP
        # requests blocks unrelated commits until their busy_timeout expires.
        await self._distribute_episodes(item, provider, metadata, media_type)
        await self._persist_candidates(item, scored, selected)
        item.match_provider = metadata.provider
        item.match_id = metadata.provider_id
        item.confidence = confidence
        item.metadata_json = _metadata_payload(metadata, item.parsed_title)
        if item.year is None and metadata.year is not None:
            item.year = metadata.year
        item.status = (
            ItemStatus.MATCHED.value
            if confidence >= 0
            else ItemStatus.NEEDS_REVIEW.value
        )
        return ScrapeOutcome(
            status=ItemStatus.MATCHED,
            confidence=confidence,
            provider=metadata.provider,
            provider_id=metadata.provider_id,
            candidate_count=len(scored),
        )

    async def _persist_candidates(
        self,
        item: MediaItem,
        scored: list[_Scored],
        selected: _Scored | None,
    ) -> None:
        await self.db.execute(delete(Candidate).where(Candidate.item_id == item.id))
        for entry in scored:
            is_selected = (
                selected is not None
                and entry.provider_name == selected.provider_name
                and entry.candidate.provider_id == selected.candidate.provider_id
            )
            self.db.add(
                Candidate(
                    item_id=item.id,
                    provider=entry.provider_name,
                    provider_id=entry.candidate.provider_id,
                    score=entry.score,
                    feature_json=asdict(entry.features),
                    raw_json=_candidate_payload(entry.candidate),
                    selected=is_selected,
                )
            )

    async def _distribute_episodes(
        self,
        item: MediaItem,
        provider: ScrapeProvider,
        metadata: Metadata,
        media_type: MediaType,
    ) -> None:
        if media_type == MediaType.MOVIE:
            return
        children = (
            await self.db.scalars(select(MediaItem).where(MediaItem.parent_id == item.id))
        ).all()
        season_items = {
            child.season: child
            for child in children
            if child.kind == ItemKind.SEASON.value and child.season is not None
        }
        episodes = [child for child in children if child.kind == ItemKind.EPISODE.value]
        for season in season_items.values():
            episodes.extend(
                (
                    await self.db.scalars(
                        select(MediaItem).where(MediaItem.parent_id == season.id)
                    )
                ).all()
            )
        if not episodes:
            return

        season_numbers = sorted(
            {episode.season if episode.season is not None else 1 for episode in episodes}
        )
        for number in season_numbers:
            candidates = _season_candidates(number, metadata.seasons)
            season_metadata: SeasonMetadata | None = None
            fetched_from = number
            for index, candidate in enumerate(candidates):
                try:
                    fetched = await provider.fetch_season(
                        metadata.provider_id, candidate
                    )
                except ProviderError:
                    continue
                if fetched.episodes or index == len(candidates) - 1:
                    season_metadata = fetched
                    fetched_from = candidate
                    break
            if season_metadata is None:
                logger.warning(
                    "provider season not found; episode metadata left empty",
                    extra={
                        "event": "scrape.season_missing",
                        "provider": metadata.provider,
                        "provider_id": metadata.provider_id,
                        "season": number,
                        "candidates": candidates,
                    },
                )
                continue
            if fetched_from != number:
                logger.warning(
                    "local season %s mapped to provider season %s",
                    number,
                    fetched_from,
                    extra={
                        "event": "scrape.season_remapped",
                        "provider": metadata.provider,
                        "provider_id": metadata.provider_id,
                        "season": number,
                        "provider_season": fetched_from,
                    },
                )
            season_item = season_items.get(number)
            if season_item is not None:
                season_item.metadata_json = {
                    "season": number,
                    "title": season_metadata.title,
                    "overview": season_metadata.overview,
                    "air_date": season_metadata.air_date,
                    "poster_url": season_metadata.poster_url,
                    "tvdb_id": season_metadata.tvdb_id,
                    "tmdb_id": season_metadata.tmdb_id,
                    "credits": _credits_payload(
                        season_metadata.credits or metadata.credits
                    ),
                }
            for episode_meta in season_metadata.episodes:
                for episode in episodes:
                    if (
                        (episode.season if episode.season is not None else 1) == number
                        and episode.episode_start == episode_meta.episode
                    ):
                        if episode_meta.title:
                            episode.parsed_title = episode_meta.title
                        episode.metadata_json = {
                            "title": episode_meta.title,
                            "air_date": episode_meta.air_date,
                            "season": number,
                            "episode": episode_meta.episode,
                            "overview": episode_meta.overview,
                            "rating": episode_meta.rating,
                            "still_url": episode_meta.still_url,
                            "external_ids": dict(episode_meta.external_ids),
                            "credits": _credits_payload(episode_meta.credits),
                        }
