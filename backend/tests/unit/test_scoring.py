import pytest
from app.domain.enums import MediaType
from app.domain.scoring import (
    apply_hard_rules,
    compute_score,
    episode_score,
    normalize_title,
    popularity_score,
    title_similarity,
    type_score,
    year_score,
)


def test_weights_sum_to_one() -> None:
    features = compute_score(
        local_titles=["繁花"],
        candidate_titles=["繁花"],
        local_year=2023,
        candidate_year=2023,
        local_media_type=MediaType.TV,
        candidate_media_type=MediaType.TV,
        local_episode_count=30,
        candidate_episode_count=30,
        popularity_rating=8.0,
    )

    assert 0 <= features.score <= 100
    assert features.score == 98


def test_exact_match_scores_high() -> None:
    features = compute_score(
        local_titles=["繁花"],
        candidate_titles=["繁花"],
        local_year=2023,
        candidate_year=2023,
        local_media_type=MediaType.TV,
        candidate_media_type=MediaType.TV,
        local_episode_count=30,
        candidate_episode_count=30,
        popularity_rating=10.0,
    )

    assert features.score == 100


def test_type_mismatch_is_eliminated() -> None:
    features = compute_score(
        local_titles=["繁花"],
        candidate_titles=["繁花"],
        local_year=2023,
        candidate_year=2023,
        local_media_type=MediaType.TV,
        candidate_media_type=MediaType.MOVIE,
        local_episode_count=30,
        candidate_episode_count=None,
        popularity_rating=10.0,
    )

    assert features.type_score == 0.0
    assert features.score == 0
    assert features.reason == "type mismatch"


def test_anime_and_tv_are_compatible() -> None:
    assert type_score(MediaType.ANIME, MediaType.TV) == 0.8
    assert type_score(MediaType.TV, MediaType.TV) == 1.0


def test_year_score_levels() -> None:
    assert year_score(2023, 2023) == 1.0
    assert year_score(2023, 2024) == 0.6
    assert year_score(2023, None) == 0.3
    assert year_score(None, 2023) == 0.3
    assert year_score(2023, 2020) == 0.0


def test_large_year_gap_caps_score_at_79() -> None:
    features = compute_score(
        local_titles=["繁花"],
        candidate_titles=["繁花"],
        local_year=2023,
        candidate_year=2019,
        local_media_type=MediaType.TV,
        candidate_media_type=MediaType.TV,
        local_episode_count=30,
        candidate_episode_count=30,
        popularity_rating=10.0,
    )

    assert features.score <= 79
    assert features.reason == "year mismatch"


def test_episode_score_unknown_is_neutral() -> None:
    assert episode_score(None, 12) == 0.5
    assert episode_score(12, None) == 0.5
    assert episode_score(12, 12) == 1.0
    assert episode_score(12, 6) == pytest.approx(0.5)


def test_popularity_score() -> None:
    assert popularity_score(None) == 0.5
    assert popularity_score(10) == 1.0
    assert popularity_score(5) == 0.5
    assert popularity_score(99) == 1.0
    assert popularity_score(-1) == 0.0


def test_title_similarity_handles_aliases_and_punctuation() -> None:
    score = title_similarity(["繁花"], ["繁 花", "Blossoms Shanghai"])

    assert score > 0.9


def test_normalize_title() -> None:
    assert normalize_title("Ｂｌｏｓｓｏｍｓ：Shanghai!") == "blossomsshanghai"


def test_hard_rules_return_cap_for_large_year_gap() -> None:
    assert apply_hard_rules(2023, 2019, 100) == 79
    assert apply_hard_rules(2023, 2024, 100) == 100
