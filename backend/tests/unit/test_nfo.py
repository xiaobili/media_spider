"""Unit tests for the Emby/Kodi NFO generator (``app.pipeline.nfo``).

Golden reference: ``docs/examples/绝命毒师``.
"""

import xml.etree.ElementTree as ET
from datetime import datetime

from app.pipeline.nfo import episode_nfo, movie_nfo, season_nfo, tvshow_nfo

XML_DECLARATION = '<?xml version="1.0" encoding="utf-8" standalone="yes"?>'
NOW = datetime(2026, 12, 11, 7, 14, 25)


def parse(xml_text: str) -> ET.Element:
    assert xml_text.startswith(XML_DECLARATION + "\n")
    assert xml_text.endswith("\n")
    return ET.fromstring(xml_text.split("\n", 1)[1])


def children_map(root: ET.Element) -> dict[str, str]:
    return {child.tag: (child.text or "") for child in root}


SHOW_METADATA = {
    "title": "绝命毒师",
    "original_title": "Breaking Bad",
    "original_language": "en",
    "rating": 8.96,
    "year": 2008,
    "content_rating": "TV-MA",
    "external_ids": {
        "imdb": "tt0903747",
        "tvdb": "81189",
        "tvrage": "18164",
    },
    "provider": "tmdb",
    "provider_id": "1396",
    "first_air_date": "2008-01-20",
    "last_air_date": "2013-09-29",
    "status": "Ended",
    "overview": "高中化学教师沃尔特·怀特被诊断患有晚期癌症。",
    "genres": ["犯罪", "剧情"],
    "networks": ["AMC"],
    "studios": ["Sony Pictures Television"],
    "keywords": ["crystal meth", "drugs"],
    "credits": [
        {
            "name": "布莱恩·克兰斯顿",
            "role": "Walter White",
            "kind": "Actor",
            "order": 0,
            "thumb": "https://image.tmdb.org/t/p/w185/bryan.jpg",
        },
        {
            "name": "文斯·吉利根",
            "role": "Creator",
            "kind": "Creator",
            "order": None,
            "thumb": "https://image.tmdb.org/t/p/w185/vince.jpg",
        },
        {
            "name": "无名氏",
            "role": "Jock",
            "kind": "Actor",
            "order": 500,
            "thumb": None,
        },
    ],
}


class TestTvshowNfo:
    def test_full_emby_fields(self) -> None:
        root = parse(
            tvshow_nfo(SHOW_METADATA, now=NOW)
        )

        assert root.tag == "tvshow"
        assert root.findtext("plot") == SHOW_METADATA["overview"]
        assert root.findtext("outline") == SHOW_METADATA["overview"]
        assert root.findtext("lockdata") == "false"
        assert root.findtext("dateadded") == "2026-12-11 07:14:25"
        assert root.findtext("title") == "绝命毒师"
        assert root.findtext("originaltitle") == "Breaking Bad"
        assert root.findtext("originallanguage") == "en"
        assert root.findtext("rating") == "8.96"
        assert root.findtext("year") == "2008"
        assert root.findtext("mpaa") == "TV-MA"
        assert root.findtext("imdb_id") == "tt0903747"
        assert root.findtext("tmdbid") == "1396"
        assert root.findtext("premiered") == "2008-01-20"
        assert root.findtext("releasedate") == "2008-01-20"
        assert root.findtext("enddate") == "2013-09-29"
        assert root.findtext("runtime") == "0"
        assert [node.text for node in root.findall("genre")] == ["犯罪", "剧情"]
        assert [node.text for node in root.findall("studio")] == [
            "AMC",
            "Sony Pictures Television",
        ]
        assert [node.text for node in root.findall("tag")] == ["crystal meth", "drugs"]
        assert root.findtext("tvrageid") == "18164"
        assert root.findtext("tvdbid") == "81189"
        assert root.findtext("id") == "81189"
        assert root.findtext("season") == "-1"
        assert root.findtext("episode") == "-1"
        assert root.findtext("status") == "Ended"
        assert root.find("art") is None
        guide = root.find("episodeguide/url")
        assert guide is not None
        assert guide.get("cache") == "81189.xml"
        assert guide.text == (
            "http://www.thetvdb.com/api/1D62F2F90030C444/series/81189/all/zh-cn.zip"
        )

    def test_actors_use_online_thumb_and_skip_missing(self) -> None:
        root = parse(tvshow_nfo(SHOW_METADATA, now=NOW))

        actors = root.findall("actor")
        assert len(actors) == 3
        assert actors[0].findtext("name") == "布莱恩·克兰斯顿"
        assert actors[0].findtext("role") == "Walter White"
        assert actors[0].findtext("type") == "Actor"
        assert actors[0].findtext("sortorder") == "0"
        assert actors[0].findtext("thumb") == "https://image.tmdb.org/t/p/w185/bryan.jpg"
        assert actors[1].findtext("type") == "Creator"
        assert actors[1].find("sortorder") is None
        assert actors[2].find("thumb") is None

    def test_uniqueid_supports_kodi(self) -> None:
        root = parse(tvshow_nfo(SHOW_METADATA, now=NOW))

        ids = {
            element.get("type"): (element.text, element.get("default"))
            for element in root.findall("uniqueid")
        }
        assert ids["tmdb"] == ("1396", "true")
        assert ids["imdb"] == ("tt0903747", None)
        assert ids["tvdb"] == ("81189", None)

    def test_missing_optional_fields_are_skipped(self) -> None:
        root = parse(tvshow_nfo({"title": "只有标题"}, now=NOW))

        assert root.findtext("title") == "只有标题"
        assert root.find("outline") is None
        assert root.find("art") is None
        assert root.find("actor") is None
        assert root.find("episodeguide") is None
        assert root.findtext("runtime") == "0"

    def test_output_is_indented_and_well_formed(self) -> None:
        xml_text = tvshow_nfo(SHOW_METADATA, now=NOW)

        assert '  <title>绝命毒师</title>' in xml_text
        assert '  <lockdata>false</lockdata>' in xml_text
        assert xml_text.endswith("</tvshow>\n")

    def test_xml_special_characters_are_escaped(self) -> None:
        root = parse(tvshow_nfo({"title": 'A & B <C> "D"'}, now=NOW))

        assert root.findtext("title") == 'A & B <C> "D"'

    def test_kodi_minimal_style_keeps_legacy_subset(self) -> None:
        root = parse(tvshow_nfo(SHOW_METADATA, style="kodi_minimal", now=NOW))

        fields = {child.tag: (child.text or "") for child in root if child.tag != "uniqueid"}
        assert fields == {
            "title": "绝命毒师",
            "originaltitle": "Breaking Bad",
            "year": "2008",
            "premiered": "2008-01-20",
            "rating": "8.96",
            "plot": SHOW_METADATA["overview"],
        }
        ids = {
            element.get("type"): element.get("default")
            for element in root.findall("uniqueid")
        }
        assert ids["tmdb"] == "true"
        assert len(ids) == 4


SEASON_METADATA = {
    "season": 1,
    "title": "第 1 季",
    "overview": "季简介",
    "air_date": "2008-01-19",
    "year": 2008,
    "tvdb_id": "30272",
    "tmdb_id": "3572",
    "credits": SHOW_METADATA["credits"],
}


class TestSeasonNfo:
    def test_full_fields(self) -> None:
        root = parse(
            season_nfo(SEASON_METADATA, now=NOW)
        )

        assert root.tag == "season"
        assert root.findtext("plot") == "季简介"
        assert root.findtext("outline") == "季简介"
        assert root.findtext("lockdata") == "false"
        assert root.findtext("dateadded") == "2026-12-11 07:14:25"
        assert root.findtext("title") == "第 1 季"
        assert root.findtext("year") == "2008"
        assert root.findtext("tvdbid") == "30272"
        assert root.findtext("tmdbid") == "3572"
        assert root.findtext("premiered") == "2008-01-19"
        assert root.findtext("releasedate") == "2008-01-19"
        assert root.find("studio") is not None
        assert root.findtext("studio") == ""
        assert root.find("art") is None
        assert root.findtext("seasonnumber") == "1"

    def test_number_is_required_and_title_defaults(self) -> None:
        root = parse(season_nfo({"season": 2}, now=NOW))

        assert root.findtext("seasonnumber") == "2"
        assert root.findtext("title") == "第 2 季"
        assert root.find("actor") is None
        assert root.find("art") is None


EPISODE_METADATA = {
    "title": "向导",
    "season": 1,
    "episode": 1,
    "air_date": "2008-01-19",
    "year": 2008,
    "rating": 8.51,
    "overview": "集简介",
    "external_ids": {"tmdb": "62085"},
    "credits": [
        {
            "name": "文斯·吉利根",
            "role": "Director",
            "kind": "Director",
            "order": None,
            "thumb": "https://image.tmdb.org/t/p/w185/vince.jpg",
        },
        {
            "name": "文斯·吉利根",
            "role": "Writer",
            "kind": "Writer",
            "order": None,
            "thumb": "https://image.tmdb.org/t/p/w185/vince.jpg",
        },
        {
            "name": "布莱恩·克兰斯顿",
            "role": "Walter White",
            "kind": "Actor",
            "order": 0,
            "thumb": "https://image.tmdb.org/t/p/w185/bryan.jpg",
        },
        {
            "name": "Aaron Hill",
            "role": "Jock",
            "kind": "GuestStar",
            "order": 500,
            "thumb": None,
        },
    ],
}


class TestEpisodeNfo:
    def test_full_fields(self) -> None:
        root = parse(
            episode_nfo(
                EPISODE_METADATA,
                showtitle="绝命毒师",
                now=NOW,
            )
        )

        assert root.tag == "episodedetails"
        assert root.findtext("plot") == "集简介"
        assert root.findtext("title") == "向导"
        assert root.findtext("showtitle") == "绝命毒师"
        assert root.findtext("season") == "1"
        assert root.findtext("episode") == "1"
        assert root.findtext("aired") == "2008-01-19"
        assert root.findtext("year") == "2008"
        assert root.findtext("rating") == "8.51"
        assert root.findtext("tmdbid") == "62085"
        assert [node.text for node in root.findall("director")] == ["文斯·吉利根"]
        assert [node.text for node in root.findall("writer")] == ["文斯·吉利根"]
        assert [node.text for node in root.findall("credits")] == ["文斯·吉利根"]
        assert root.find("studio") is not None
        assert root.findtext("studio") == ""
        assert root.find("art") is None
        assert root.find("fileinfo/streamdetails") is not None

    def test_actor_types_and_sortorder(self) -> None:
        root = parse(episode_nfo(EPISODE_METADATA, showtitle="绝命毒师", now=NOW))

        actors = root.findall("actor")
        assert [(actor.findtext("name"), actor.findtext("type")) for actor in actors] == [
            ("布莱恩·克兰斯顿", "Actor"),
            ("Aaron Hill", "GuestStar"),
        ]
        assert actors[0].findtext("sortorder") == "0"
        assert actors[1].findtext("sortorder") == "500"
        assert actors[1].find("thumb") is None

    def test_minimal_episode_has_required_number_fields(self) -> None:
        root = parse(episode_nfo({"title": "E1", "season": 1, "episode": 3}, now=NOW))

        assert root.findtext("title") == "E1"
        assert root.findtext("season") == "1"
        assert root.findtext("episode") == "3"
        assert root.findtext("showtitle") is None
        assert root.find("art") is None
        assert root.find("actor") is None


MOVIE_METADATA = {
    "title": "泥面人",
    "original_title": "The Clay Man",
    "original_language": "zh",
    "year": 2026,
    "release_date": "2026-01-02",
    "runtime_minutes": 118,
    "content_rating": "R",
    "rating": 8.6,
    "overview": "一部电影",
    "genres": ["剧情"],
    "studios": ["Studio A"],
    "keywords": ["clay"],
    "external_ids": {"imdb": "tt0000042"},
    "provider": "tmdb",
    "provider_id": "42",
    "credits": [
        {
            "name": "主演",
            "role": "Hero",
            "kind": "Actor",
            "order": 0,
            "thumb": "https://image.tmdb.org/t/p/w185/hero.jpg",
        },
        {
            "name": "导演",
            "role": "Director",
            "kind": "Director",
            "order": None,
            "thumb": None,
        },
    ],
}


class TestMovieNfo:
    def test_full_fields(self) -> None:
        root = parse(
            movie_nfo(MOVIE_METADATA, now=NOW)
        )

        assert root.tag == "movie"
        assert root.findtext("title") == "泥面人"
        assert root.findtext("originaltitle") == "The Clay Man"
        assert root.findtext("originallanguage") == "zh"
        assert root.findtext("year") == "2026"
        assert root.findtext("premiered") == "2026-01-02"
        assert root.findtext("releasedate") == "2026-01-02"
        assert root.findtext("runtime") == "118"
        assert root.findtext("mpaa") == "R"
        assert root.findtext("imdb_id") == "tt0000042"
        assert root.findtext("tmdbid") == "42"
        assert [node.text for node in root.findall("genre")] == ["剧情"]
        assert [node.text for node in root.findall("studio")] == ["Studio A"]
        assert [node.text for node in root.findall("tag")] == ["clay"]
        assert root.find("art") is None
        assert [node.text for node in root.findall("director")] == ["导演"]
        assert root.find("fileinfo/streamdetails") is not None

    def test_missing_optional_fields_are_skipped(self) -> None:
        root = parse(movie_nfo({"title": "Only Title"}, now=NOW))

        assert children_map(root)["title"] == "Only Title"
        assert root.find("rating") is None
        assert root.find("art") is None
        assert root.find("runtime") is None


class TestXmlSafety:
    def test_output_is_well_formed_for_all_types(self) -> None:
        samples = [
            movie_nfo({"title": "m"}, now=NOW),
            tvshow_nfo({"title": "t"}, now=NOW),
            season_nfo({"season": 1}, now=NOW),
            episode_nfo({"title": "e", "season": 1, "episode": 1}, now=NOW),
        ]
        for xml_text in samples:
            assert xml_text.startswith(XML_DECLARATION + "\n")
            ET.fromstring(xml_text.split("\n", 1)[1])

    def test_no_entity_passthrough(self) -> None:
        xml_text = movie_nfo({"title": "&lt;script&gt;"}, now=NOW)

        assert "&amp;lt;script&amp;gt;" in xml_text
