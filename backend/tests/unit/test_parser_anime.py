from app.domain.enums import EpisodeKind, Layout, MediaType
from app.pipeline.parser import parse_file


def test_release_group_directory_does_not_pollute_title_or_episode() -> None:
    parsed = parse_file(
        "/欺诈游戏/[Group][欺诈游戏 LIAR GAME][01-26][1080p]/"
        "[Group][LIAR GAME][05][1080p][CHS].mkv",
        MediaType.ANIME,
    )

    assert parsed.layout == Layout.ANIME_RELEASE
    assert parsed.title == "欺诈游戏"
    assert parsed.episode_start == 5
    assert parsed.episode_end == 5


def test_first_bracket_group_is_release_group() -> None:
    parsed = parse_file(
        "/Show/[Group] Show - 01 [1080p][CHS].mkv", MediaType.ANIME
    )

    assert parsed.release_group == "Group"
    assert "CHS" in parsed.subtitle_tags


def test_subtitle_tags_are_not_release_group() -> None:
    parsed = parse_file(
        "/Show/Show - 02 [1080p][JPSC][ASSx2].mkv", MediaType.ANIME
    )

    assert parsed.release_group is None
    assert "JPSC" in parsed.subtitle_tags
    assert "ASSx2" in parsed.subtitle_tags


def test_special_episode_maps_to_season_zero() -> None:
    parsed = parse_file("/Show/[Group] Show SP02 [1080p].mkv", MediaType.ANIME)

    assert parsed.episode_kind == EpisodeKind.SPECIAL
    assert parsed.season == 0
    assert parsed.episode_start == 2


def test_opening_is_ignored_by_default() -> None:
    parsed = parse_file("/Show/[Group] Show NCOP [1080p].mkv", MediaType.ANIME)

    assert parsed.episode_kind == EpisodeKind.OP
    assert parsed.ignored is True
    assert parsed.ignore_reason == "opening"


def test_ending_is_ignored_by_default() -> None:
    parsed = parse_file("/Show/[Group] Show NCED02 [1080p].mkv", MediaType.ANIME)

    assert parsed.episode_kind == EpisodeKind.ED
    assert parsed.ignored is True
    assert parsed.ignore_reason == "ending"
    assert parsed.episode_start == 2


def test_chinese_episode_marker() -> None:
    parsed = parse_file("/Show/[Group] Show 第05话 [1080p].mkv", MediaType.ANIME)

    assert parsed.episode_start == 5
