"""Candidate scoring (design §8.4.3).

``score = 100 * (0.45*title + 0.20*year + 0.15*type + 0.10*episode + 0.10*popularity)``
"""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

from rapidfuzz import fuzz

from app.domain.enums import MediaType

TITLE_WEIGHT = 0.45
YEAR_WEIGHT = 0.20
TYPE_WEIGHT = 0.15
EPISODE_WEIGHT = 0.10
POPULARITY_WEIGHT = 0.10


@dataclass(frozen=True, slots=True)
class ScoreFeatures:
    title_similarity: float
    year_score: float
    type_score: float
    episode_score: float
    popularity_score: float
    score: int
    reason: str | None = None


def normalize_title(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title).casefold()
    cleaned = "".join(char if char.isalnum() else " " for char in normalized)
    return "".join(cleaned.split())


def title_similarity(local_titles: Sequence[str], candidate_titles: Sequence[str]) -> float:
    local = [normalize_title(title) for title in local_titles]
    candidate = [normalize_title(title) for title in candidate_titles]
    best = 0.0
    for left in local:
        if not left:
            continue
        for right in candidate:
            if not right:
                continue
            best = max(best, fuzz.WRatio(left, right) / 100.0)
    return best


def year_score(local_year: int | None, candidate_year: int | None) -> float:
    if local_year is None or candidate_year is None:
        return 0.3
    difference = abs(local_year - candidate_year)
    if difference == 0:
        return 1.0
    if difference == 1:
        return 0.6
    return 0.0


def _as_media_type(value: MediaType | str) -> MediaType:
    return value if isinstance(value, MediaType) else MediaType(value)


def type_score(local_type: MediaType | str, candidate_type: MediaType | str) -> float:
    local = _as_media_type(local_type)
    candidate = _as_media_type(candidate_type)
    if local == candidate:
        return 1.0
    if {local, candidate} == {MediaType.TV, MediaType.ANIME}:
        return 0.8
    return 0.0


def episode_score(
    local_episode_count: int | None, candidate_episode_count: int | None
) -> float:
    if local_episode_count is None or candidate_episode_count is None:
        return 0.5
    if local_episode_count <= 0:
        return 0.5
    return min(1.0, candidate_episode_count / local_episode_count)


def popularity_score(rating: float | None) -> float:
    if rating is None:
        return 0.5
    return max(0.0, min(1.0, rating / 10.0))


def apply_hard_rules(
    local_year: int | None, candidate_year: int | None, score: int
) -> int:
    if (
        local_year is not None
        and candidate_year is not None
        and abs(local_year - candidate_year) > 2
    ):
        return min(score, 79)
    return score


def compute_score(
    *,
    local_titles: Sequence[str],
    candidate_titles: Sequence[str],
    local_year: int | None,
    candidate_year: int | None,
    local_media_type: MediaType | str,
    candidate_media_type: MediaType | str,
    local_episode_count: int | None,
    candidate_episode_count: int | None,
    popularity_rating: float | None,
) -> ScoreFeatures:
    title = title_similarity(local_titles, candidate_titles)
    year = year_score(local_year, candidate_year)
    media_type = type_score(local_media_type, candidate_media_type)
    episode = episode_score(local_episode_count, candidate_episode_count)
    popularity = popularity_score(popularity_rating)

    raw_score = round(
        100
        * (
            TITLE_WEIGHT * title
            + YEAR_WEIGHT * year
            + TYPE_WEIGHT * media_type
            + EPISODE_WEIGHT * episode
            + POPULARITY_WEIGHT * popularity
        )
    )

    reason: str | None = None
    score = raw_score
    if media_type == 0.0:
        score = 0
        reason = "type mismatch"
    else:
        score = apply_hard_rules(local_year, candidate_year, raw_score)
        if score != raw_score:
            reason = "year mismatch"

    return ScoreFeatures(
        title_similarity=title,
        year_score=year,
        type_score=media_type,
        episode_score=episode,
        popularity_score=popularity,
        score=score,
        reason=reason,
    )
