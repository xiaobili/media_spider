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


def _unique_ids(metadata: Mapping[str, Any]) -> list[tuple[str, str, bool]]:
    """Provider/external ids as ``(type, value, is_default)`` tuples."""
    ids: dict[str, str] = {}
    external = metadata.get("external_ids")
    if isinstance(external, Mapping):
        for key, value in external.items():
            text = _text(value)
            if isinstance(key, str) and key and text is not None:
                ids[key] = text
    provider = _text(metadata.get("provider"))
    provider_id = _text(metadata.get("provider_id"))
    if provider and provider_id and provider not in ids:
        ids[provider] = provider_id

    default_type = provider if provider in ids else None
    return [
        (id_type, value, id_type == default_type)
        for id_type, value in ids.items()
    ]


def _add_common_fields(root: ET.Element, metadata: Mapping[str, Any]) -> None:
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "year", metadata.get("year"))
    _add(root, "premiered", metadata.get("premiered"))
    _add(root, "rating", metadata.get("rating"))
    _add(root, "plot", metadata.get("overview"))
    for id_type, value, is_default in _unique_ids(metadata):
        element = ET.SubElement(root, "uniqueid", {"type": id_type})
        if is_default:
            element.set("default", "true")
        element.text = value


def movie_nfo(metadata: Mapping[str, Any]) -> str:
    """Render a ``<movie>`` NFO from a movie item's metadata payload."""
    root = ET.Element("movie")
    _add_common_fields(root, metadata)
    return _serialize(root)


def tvshow_nfo(metadata: Mapping[str, Any]) -> str:
    """Render a ``<tvshow>`` NFO from a tv item's metadata payload."""
    root = ET.Element("tvshow")
    _add_common_fields(root, metadata)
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
