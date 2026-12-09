from typing import Any

import pytest
from app.domain.enums import MediaType
from app.domain.naming import (
    DEFAULT_TEMPLATES,
    NamingError,
    render_template,
    render_with_fallback,
    sanitize_relative_path,
    sanitize_variable,
    validate_template,
)


def context(**overrides: Any) -> dict[str, Any]:
    values: dict[str, Any] = {
        "title": "泥面人",
        "original_title": None,
        "year": 2026,
        "season": 1,
        "episode": 1,
        "episode_end": 1,
        "episode_title": None,
        "resolution": "2160p",
        "source": "Blu-ray",
        "video_codec": "H.265",
        "audio_codec": "DTS-HD",
        "group": None,
        "ext": ".mkv",
    }
    values.update(overrides)
    return values


def test_default_templates_cover_all_media_types() -> None:
    assert set(DEFAULT_TEMPLATES) == {MediaType.MOVIE, MediaType.TV, MediaType.ANIME}


def test_movie_template_with_year() -> None:
    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.MOVIE], context())
    )

    assert path == "/泥面人 (2026)/泥面人 (2026).mkv"


def test_movie_template_without_year() -> None:
    values = context(year=None, ext=".mp4")

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.MOVIE], values)
    )

    assert path == "/泥面人/泥面人.mp4"


def test_tv_template() -> None:
    values = context(title="Show")

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.TV], values)
    )

    assert path == "/Show/Season 01/Show - S01E01.mkv"


def test_multi_episode_range_in_filename() -> None:
    values = context(title="Show", episode=1, episode_end=2)

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.TV], values)
    )

    assert path.endswith("Show - S01E01-E02.mkv")


def test_anime_template_includes_episode_title() -> None:
    values = context(title="葬送的芙莉莲", episode_title="第一集")

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.ANIME], values)
    )

    assert path == "/葬送的芙莉莲/Season 01/葬送的芙莉莲 - S01E01 - 第一集.mkv"


def test_anime_template_omits_empty_episode_title() -> None:
    values = context(title="葬送的芙莉莲", episode_title=None)

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.ANIME], values)
    )

    assert path.endswith("S01E01.mkv")


def test_illegal_characters_are_replaced() -> None:
    assert sanitize_variable("A/B:C*?") == "A_B_C__"

    values = context(title=sanitize_variable("A/B:C*?"))
    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.MOVIE], values)
    )
    assert path == "/A_B_C__ (2026)/A_B_C__ (2026).mkv"
    assert ":" not in path and "*" not in path and "?" not in path


def test_trailing_dots_and_spaces_are_removed() -> None:
    values = context(title=sanitize_variable("Ends with dot. "))

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.MOVIE], values)
    )

    assert path == "/Ends with dot (2026)/Ends with dot (2026).mkv"


def test_long_segment_is_truncated_preserving_extension() -> None:
    long_title = "长" * 200
    values = context(title=long_title, year=None)

    path = sanitize_relative_path(
        render_template(DEFAULT_TEMPLATES[MediaType.MOVIE], values)
    )

    segment = path.rstrip("/").rsplit("/", 1)[-1]
    assert len(segment) == 120
    assert segment.endswith(".mkv")
    assert segment.startswith("长" * 116)


def test_relative_segments_cannot_escape() -> None:
    path = sanitize_relative_path(render_template("../{{ title }}", context()))

    assert ".." not in path.split("/")
    assert path.startswith("/_/")


def test_invalid_template_raises() -> None:
    with pytest.raises(NamingError):
        render_template("{{ title ", context())
    with pytest.raises(NamingError):
        validate_template("{{ title ")


def test_missing_variable_raises() -> None:
    with pytest.raises(NamingError):
        render_template("{{ missing_variable }}", context())


def test_render_with_fallback_uses_default_and_reports_warning() -> None:
    path, warning = render_with_fallback(
        "{{ title ",
        DEFAULT_TEMPLATES[MediaType.MOVIE],
        context(),
    )

    assert path == "/泥面人 (2026)/泥面人 (2026).mkv"
    assert warning is not None and "回退" in warning


def test_valid_template_passes_validation() -> None:
    validate_template(DEFAULT_TEMPLATES[MediaType.TV])
