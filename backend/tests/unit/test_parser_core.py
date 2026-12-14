from app.domain.enums import Layout, MediaType
from app.pipeline.parser import detect_layout, parse_file


def test_detect_layouts() -> None:
    assert detect_layout("/Movie/1080p.mkv", MediaType.MOVIE) == Layout.MOVIE
    assert detect_layout("/Show/01.mkv", MediaType.TV) == Layout.TV_FLAT
    assert detect_layout("/Show/Season 01/01.mkv", MediaType.TV) == Layout.TV_SEASON
    assert detect_layout("/Show/S02/01.mkv", MediaType.TV) == Layout.TV_SEASON
    assert (
        detect_layout("/Show/【第一季】4k典藏版/01.mkv", MediaType.TV)
        == Layout.TV_SEASON
    )
    assert detect_layout("/Show/01.mkv", MediaType.ANIME) == Layout.ANIME_RELEASE


def test_year_is_taken_from_parent_directory() -> None:
    parsed = parse_file("/Movie (2023)/1080p.mkv", MediaType.MOVIE)

    assert parsed.title == "Movie"
    assert parsed.year == 2023


def test_movie_does_not_infer_episode_from_resolution() -> None:
    parsed = parse_file("/Movie/1080p.mkv", MediaType.MOVIE)

    assert parsed.episode_start is None
    assert "episode missing" not in parsed.warnings


def test_missing_episode_adds_warning() -> None:
    parsed = parse_file("/Show/no-episode-here.mkv", MediaType.TV)

    assert parsed.episode_start is None
    assert "episode missing" in parsed.warnings


def test_leading_digit_fallback() -> None:
    parsed = parse_file("/Show/07.mkv", MediaType.TV)

    assert parsed.title == "Show"
    assert parsed.episode_start == 7
    assert parsed.episode_end == 7


_ZW_NAME = "0\u200b\u200b\u200c1\u200d\u200c\u200b.mp4"


def test_zero_width_characters_inside_episode_number() -> None:
    # Cloud drives and chat apps smuggle zero-width characters into names;
    # the file displays as "01.mp4" but the digits are split by Cf chars.
    parsed = parse_file(f"/玉茗茶骨/{_ZW_NAME}", MediaType.TV)

    assert parsed.title == "玉茗茶骨"
    assert parsed.episode_start == 1
    assert parsed.episode_end == 1
    assert "episode missing" not in parsed.warnings


def test_zero_width_characters_do_not_pollute_title() -> None:
    parsed = parse_file("/亮\u200b剑/01.mp4", MediaType.TV)

    assert parsed.title == "亮剑"
    assert parsed.episode_start == 1


def test_episode_glued_to_show_title() -> None:
    parsed = parse_file("/亮剑/亮剑01.mp4", MediaType.TV)

    assert parsed.title == "亮剑"
    assert parsed.episode_start == 1
    assert parsed.episode_end == 1


def test_glued_numeric_suffix_must_match_show_title() -> None:
    parsed = parse_file("/Show/Extras2024.mp4", MediaType.TV)

    assert parsed.episode_start is None


def test_four_digit_year_glued_to_title_is_not_an_episode() -> None:
    parsed = parse_file("/Show/Show2024.mp4", MediaType.TV)

    assert parsed.episode_start is None


def test_year_in_show_directory_is_not_a_season() -> None:
    parsed = parse_file("/亮剑 (2005)/01.mp4", MediaType.TV)

    assert parsed.title == "亮剑"
    assert parsed.year == 2005
    assert parsed.season == 1
    assert parsed.episode_start == 1


def test_multi_episode_range() -> None:
    parsed = parse_file("/Show/01-02.mkv", MediaType.TV)

    assert parsed.episode_start == 1
    assert parsed.episode_end == 2


def test_season_number_from_directory_overrides_guessit() -> None:
    parsed = parse_file("/Show/Season 03/S03E04.mkv", MediaType.TV)

    assert parsed.season == 3
    assert parsed.episode_start == 4


def test_bracketed_chinese_season_directory_with_tags() -> None:
    parsed = parse_file("/老友记/【第一季】4k典藏版/01.mp4", MediaType.TV)

    assert parsed.layout == Layout.TV_SEASON
    assert parsed.title == "老友记"
    assert parsed.season == 1
    assert parsed.episode_start == 1


def test_uhd_bracketed_season_directory_with_release_tags() -> None:
    parsed = parse_file(
        "/老友记/【第四季】4K.UHD蓝光原盘REMUX 杜比视界 内封精修简英双语&简中特效sup字幕/"
        "S04E01.2160p.UHD.BluRay.REMUX.HEVC.DV.HDR.DTS-HD.MA.5.1.mkv",
        MediaType.TV,
    )

    assert parsed.layout == Layout.TV_SEASON
    assert parsed.title == "老友记"
    assert parsed.season == 4
    assert parsed.episode_start == 1
    assert parsed.dynamic_range == "DV"


def test_chinese_season_directory() -> None:
    parsed = parse_file("/Show/第十二季/03.mkv", MediaType.TV)

    assert parsed.layout == Layout.TV_SEASON
    assert parsed.title == "Show"
    assert parsed.season == 12


def test_season_directory_with_leading_token_and_quality_tag() -> None:
    parsed = parse_file("/Show/第2季 2160p/04.mkv", MediaType.TV)

    assert parsed.layout == Layout.TV_SEASON
    assert parsed.title == "Show"
    assert parsed.season == 2


def test_title_with_season_words_is_not_a_season_directory() -> None:
    parsed = parse_file("/Show/老友记 第一季 特辑/01.mkv", MediaType.TV)

    assert parsed.layout == Layout.TV_FLAT


def test_parse_file_memoizes_guessit(monkeypatch) -> None:
    import app.pipeline.parser as parser_module
    from app.domain.enums import MediaType

    calls = 0
    original = parser_module._guess

    def counting(text: str, media_type: MediaType):
        nonlocal calls
        calls += 1
        return original(text, media_type)

    monkeypatch.setattr(parser_module, "_guess", counting)
    parse_file.cache_clear()
    path = "/CacheTestShow/Season 01/CacheTestShow.S01E01.mkv"
    try:
        parse_file(path, MediaType.TV)
        parse_file(path, MediaType.TV)
        assert calls == 1
        parse_file(path, MediaType.MOVIE)
        assert calls == 2
    finally:
        parse_file.cache_clear()
