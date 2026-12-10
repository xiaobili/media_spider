"""Unit tests for the STRM filename/content generator (``app.pipeline.strm``)."""

import pytest
from app.pipeline.strm import DEFAULT_STRM_TEMPLATE, render_strm_content, strm_filename


class TestStrmFilename:
    def test_replaces_video_extension(self) -> None:
        assert strm_filename("/TV/繁花/Season 01/繁花 - S01E01.mkv") == (
            "/TV/繁花/Season 01/繁花 - S01E01.strm"
        )

    def test_movie_path(self) -> None:
        assert strm_filename("/Movies/泥面人 (2026)/泥面人 (2026).mp4") == (
            "/Movies/泥面人 (2026)/泥面人 (2026).strm"
        )

    def test_uppercase_extension(self) -> None:
        assert strm_filename("/a/b/Show.MKV") == "/a/b/Show.strm"

    def test_extension_in_directory_names_is_untouched(self) -> None:
        assert strm_filename("/v1.0/lib/movie.mkv") == "/v1.0/lib/movie.strm"

    def test_missing_extension_raises(self) -> None:
        with pytest.raises(ValueError, match="extension"):
            strm_filename("/a/b/noext")

    def test_trailing_dot_raises(self) -> None:
        with pytest.raises(ValueError, match="extension"):
            strm_filename("/a/b/name.")


class TestRenderStrmContent:
    def test_default_template_appends_newline(self) -> None:
        assert render_strm_content("https://example.com/api/stream/tok123") == (
            "https://example.com/api/stream/tok123\n"
        )

    def test_default_template_constant(self) -> None:
        assert DEFAULT_STRM_TEMPLATE == "{{ playback_url }}\n"

    def test_explicit_none_uses_default_template(self) -> None:
        assert render_strm_content("http://h/x", None) == "http://h/x\n"

    def test_custom_template(self) -> None:
        template = "#EXTINF:-1,{{ playback_url }}\n"

        assert render_strm_content("http://h/v.strm", template) == ("#EXTINF:-1,http://h/v.strm\n")

    def test_custom_template_multiple_placeholders(self) -> None:
        template = "{{ playback_url }}|{{ playback_url }}"

        assert render_strm_content("u", template) == "u|u"

    def test_custom_template_without_placeholder(self) -> None:
        assert render_strm_content("u", "static") == "static"

    def test_placeholder_with_extra_whitespace_is_not_replaced(self) -> None:
        assert render_strm_content("u", "{{playback_url}}") == "{{playback_url}}"

    def test_url_with_special_characters_is_verbatim(self) -> None:
        url = "http://h/api/stream/tok?a=1&b=<x>"

        assert render_strm_content(url) == url + "\n"
