"""Unit tests for the Kodi NFO generator (``app.pipeline.nfo``)."""

import xml.etree.ElementTree as ET

from app.pipeline.nfo import episode_nfo, movie_nfo, season_nfo, tvshow_nfo

XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>'


def parse(xml_text: str) -> ET.Element:
    assert xml_text.startswith(XML_DECLARATION)
    body = xml_text[len(XML_DECLARATION) :]
    return ET.fromstring(body)


def children_map(root: ET.Element) -> dict[str, str]:
    return {child.tag: (child.text or "") for child in root}


class TestMovieNfo:
    def test_full_fields(self) -> None:
        root = parse(
            movie_nfo(
                {
                    "title": "泥面人",
                    "original_title": "The Clay Man",
                    "year": 2026,
                    "premiered": "2026-01-02",
                    "overview": "一部电影",
                }
            )
        )

        assert root.tag == "movie"
        fields = children_map(root)
        assert fields["title"] == "泥面人"
        assert fields["originaltitle"] == "The Clay Man"
        assert fields["year"] == "2026"
        assert fields["premiered"] == "2026-01-02"
        assert fields["plot"] == "一部电影"

    def test_missing_optional_fields_are_skipped(self) -> None:
        root = parse(movie_nfo({"title": "Only Title"}))

        fields = children_map(root)
        assert fields == {"title": "Only Title"}

    def test_none_and_empty_values_are_skipped(self) -> None:
        root = parse(
            movie_nfo(
                {
                    "title": "T",
                    "original_title": None,
                    "year": None,
                    "premiered": "",
                    "overview": None,
                }
            )
        )

        assert children_map(root) == {"title": "T"}

    def test_xml_special_characters_are_escaped(self) -> None:
        root = parse(movie_nfo({"title": 'A & B <C> "D"', "overview": "1 < 2 & 3 > 2"}))

        assert root.findtext("title") == 'A & B <C> "D"'
        assert root.findtext("plot") == "1 < 2 & 3 > 2"

    def test_raw_output_escapes_ampersand(self) -> None:
        xml_text = movie_nfo({"title": "A & B"})

        assert "A &amp; B" in xml_text
        assert "A & B" not in xml_text

    def test_year_as_string_is_accepted(self) -> None:
        root = parse(movie_nfo({"title": "T", "year": "2026"}))

        assert root.findtext("year") == "2026"


class TestTvshowNfo:
    def test_full_fields(self) -> None:
        root = parse(
            tvshow_nfo(
                {
                    "title": "繁花",
                    "original_title": "Blossoms Shanghai",
                    "year": 2023,
                    "premiered": "2023-12-27",
                }
            )
        )

        assert root.tag == "tvshow"
        fields = children_map(root)
        assert fields["title"] == "繁花"
        assert fields["originaltitle"] == "Blossoms Shanghai"
        assert fields["year"] == "2023"
        assert fields["premiered"] == "2023-12-27"

    def test_missing_fields_are_skipped(self) -> None:
        root = parse(tvshow_nfo({"title": "繁花"}))

        assert children_map(root) == {"title": "繁花"}


class TestSeasonNfo:
    def test_season_number_with_title(self) -> None:
        root = parse(season_nfo(1, title="第一季"))

        assert root.tag == "season"
        fields = children_map(root)
        assert fields["seasonnumber"] == "1"
        assert fields["title"] == "第一季"

    def test_season_number_without_title(self) -> None:
        root = parse(season_nfo(2))

        assert children_map(root) == {"seasonnumber": "2"}

    def test_empty_title_is_skipped(self) -> None:
        root = parse(season_nfo(0, title=""))

        assert children_map(root) == {"seasonnumber": "0"}


class TestEpisodeNfo:
    def test_full_fields(self) -> None:
        root = parse(
            episode_nfo(
                {
                    "title": "第一集",
                    "season": 1,
                    "episode": 3,
                    "air_date": "2024-01-10",
                    "overview": "剧情简介",
                }
            )
        )

        assert root.tag == "episodedetails"
        fields = children_map(root)
        assert fields["title"] == "第一集"
        assert fields["season"] == "1"
        assert fields["episode"] == "3"
        assert fields["aired"] == "2024-01-10"
        assert fields["plot"] == "剧情简介"

    def test_missing_optional_fields_are_skipped(self) -> None:
        root = parse(episode_nfo({"title": "E1", "season": 1, "episode": 1}))

        fields = children_map(root)
        assert fields == {"title": "E1", "season": "1", "episode": "1"}

    def test_missing_numbers_are_skipped(self) -> None:
        root = parse(episode_nfo({"title": "E1"}))

        assert children_map(root) == {"title": "E1"}

    def test_xml_special_characters_are_escaped(self) -> None:
        xml_text = episode_nfo({"title": "Tom & Jerry", "season": 1, "episode": 1})

        assert "Tom &amp; Jerry" in xml_text


class TestXmlSafety:
    def test_output_is_well_formed_for_all_types(self) -> None:
        samples = [
            movie_nfo({"title": "m"}),
            tvshow_nfo({"title": "t"}),
            season_nfo(1),
            episode_nfo({"title": "e", "season": 1, "episode": 1}),
        ]
        for xml_text in samples:
            assert xml_text.startswith(XML_DECLARATION)
            ET.fromstring(xml_text)

    def test_no_entity_passthrough(self) -> None:
        xml_text = movie_nfo({"title": "&lt;script&gt;"})

        assert "&amp;lt;script&amp;gt;" in xml_text


class TestExternalIdsAndRatings:
    def test_movie_rating_and_uniqueids(self) -> None:
        root = parse(
            movie_nfo(
                {
                    "title": "泥面人",
                    "rating": 8.6,
                    "provider": "tmdb",
                    "provider_id": 42,
                    "external_ids": {"imdb": "tt0000042", "tvdb": "7"},
                }
            )
        )

        assert root.findtext("rating") == "8.6"
        ids = {
            element.get("type"): (element.text, element.get("default"))
            for element in root.findall("uniqueid")
        }
        assert ids["tmdb"] == ("42", "true")
        assert ids["imdb"] == ("tt0000042", None)
        assert ids["tvdb"] == ("7", None)

    def test_tvshow_plot_rating_and_bangumi_uniqueid(self) -> None:
        root = parse(
            tvshow_nfo(
                {
                    "title": "繁花",
                    "overview": "上海往事",
                    "rating": 9.0,
                    "provider": "bangumi",
                    "provider_id": 456,
                }
            )
        )

        assert root.findtext("plot") == "上海往事"
        assert root.findtext("rating") == "9.0"
        [uniqueid] = root.findall("uniqueid")
        assert uniqueid.get("type") == "bangumi"
        assert uniqueid.get("default") == "true"
        assert uniqueid.text == "456"

    def test_unknown_external_id_types_are_emitted(self) -> None:
        root = parse(
            movie_nfo({"title": "T", "external_ids": {"letterboxd": "abc"}})
        )

        [uniqueid] = root.findall("uniqueid")
        assert uniqueid.get("type") == "letterboxd"
        assert uniqueid.get("default") is None
