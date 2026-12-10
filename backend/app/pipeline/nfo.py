"""Kodi-compatible NFO XML generators.

Pure functions: structured metadata in, XML text out. Built with
``xml.etree.ElementTree`` so all values are strictly XML-escaped; generation
only (never parsing external input), so no external entities are involved.

Field sources are the ``media_items.metadata_json`` payloads written by the
scraper (top-level movie/tv items hold ``title`` / ``original_title`` /
``year`` / ``overview``; episode items hold ``title`` / ``season`` /
``episode`` / ``air_date``). Missing or empty fields skip their tag; only the
player-recognized subset in docs/backend-design.md is emitted.
"""

import xml.etree.ElementTree as ET
from collections.abc import Mapping
from typing import Any

_XML_DECLARATION = '<?xml version="1.0" encoding="UTF-8"?>'


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _add(root: ET.Element, tag: str, value: Any) -> None:
    text = _text(value)
    if text is None:
        return
    ET.SubElement(root, tag).text = text


def _serialize(root: ET.Element) -> str:
    return _XML_DECLARATION + ET.tostring(root, encoding="unicode")


def movie_nfo(metadata: Mapping[str, Any]) -> str:
    """Render a ``<movie>`` NFO from a movie item's metadata payload."""
    root = ET.Element("movie")
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "year", metadata.get("year"))
    _add(root, "premiered", metadata.get("premiered"))
    _add(root, "plot", metadata.get("overview"))
    return _serialize(root)


def tvshow_nfo(metadata: Mapping[str, Any]) -> str:
    """Render a ``<tvshow>`` NFO from a tv item's metadata payload."""
    root = ET.Element("tvshow")
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "year", metadata.get("year"))
    _add(root, "premiered", metadata.get("premiered"))
    return _serialize(root)


def season_nfo(season_number: int, title: str | None = None) -> str:
    """Render a ``<season>`` NFO for one season of a tv item."""
    root = ET.Element("season")
    _add(root, "seasonnumber", season_number)
    _add(root, "title", title)
    return _serialize(root)


def episode_nfo(metadata: Mapping[str, Any]) -> str:
    """Render an ``<episodedetails>`` NFO from an episode item's payload."""
    root = ET.Element("episodedetails")
    _add(root, "title", metadata.get("title"))
    _add(root, "season", metadata.get("season"))
    _add(root, "episode", metadata.get("episode"))
    _add(root, "aired", metadata.get("air_date") or metadata.get("aired"))
    _add(root, "plot", metadata.get("overview") or metadata.get("plot"))
    return _serialize(root)
