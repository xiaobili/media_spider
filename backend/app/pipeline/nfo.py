"""Emby/Kodi-compatible NFO XML generators.

Pure functions: structured metadata in, XML text out. Built with
``xml.etree.ElementTree`` so all values are strictly XML-escaped; generation
only (never parsing external input), so no external entities are involved.

The default ``emby_full`` style follows ``docs/examples/绝命毒师`` (see
``docs/metadata-spec.md``): flat id tags plus Kodi ``uniqueid``, cast/crew
with online thumbnails and episode guides. Images are not referenced in NFO;
Emby/Jellyfin discover canonical filenames (``folder.jpg`` etc.) directly. ``kodi_minimal`` keeps
the earlier small subset for libraries that opt out.
"""

import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

_XML_DECLARATION = '<?xml version="1.0" encoding="utf-8" standalone="yes"?>'
_TVDB_EPISODE_GUIDE_KEY = "1D62F2F90030C444"
_DATEADDED = re.compile(r"<dateadded>.*?</dateadded>")


def same_written_content(existing: bytes, content: str) -> bool:
    """Compare written text, ignoring the volatile NFO ``dateadded`` stamp."""
    encoded = content.encode("utf-8")
    if existing == encoded:
        return True
    try:
        current = existing.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return _DATEADDED.sub("", current) == _DATEADDED.sub("", content)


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


def _add_many(root: ET.Element, tag: str, values: Any) -> None:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes)):
        return
    for value in values:
        _add(root, tag, value)


def _bool(value: bool) -> str:
    return "true" if value else "false"


def _serialize(root: ET.Element) -> str:
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    return f"{_XML_DECLARATION}\n{body}\n"


def _dateadded(now: datetime | None) -> str:
    return (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")


def _year_of(value: Any) -> str | None:
    text = _text(value)
    if text and len(text) >= 4 and text[:4].isdigit():
        return text[:4]
    return None


def _external_ids(metadata: Mapping[str, Any]) -> dict[str, str]:
    ids: dict[str, str] = {}
    external = metadata.get("external_ids")
    if isinstance(external, Mapping):
        for key, value in external.items():
            text = _text(value)
            if isinstance(key, str) and key and text is not None:
                ids[key] = text
    if "tmdb" not in ids and metadata.get("provider") == "tmdb":
        text = _text(metadata.get("provider_id"))
        if text is not None:
            ids["tmdb"] = text
    return ids


def _unique_ids(metadata: Mapping[str, Any]) -> list[tuple[str, str, bool]]:
    """Provider/external ids as ``(type, value, is_default)`` tuples."""
    ids = _external_ids(metadata)
    provider = _text(metadata.get("provider"))
    provider_id = _text(metadata.get("provider_id"))
    if provider and provider_id and provider not in ids:
        ids[provider] = provider_id
    default_type = provider if provider in ids else None
    return [
        (id_type, value, id_type == default_type) for id_type, value in ids.items()
    ]


def _people(metadata: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    credits = metadata.get("credits")
    if not isinstance(credits, Sequence) or isinstance(credits, (str, bytes)):
        return []
    return [credit for credit in credits if isinstance(credit, Mapping)]


def _add_actor(root: ET.Element, person: Mapping[str, Any]) -> None:
    name = _text(person.get("name"))
    if name is None:
        return
    actor = ET.SubElement(root, "actor")
    _add(actor, "name", name)
    _add(actor, "role", person.get("role"))
    _add(actor, "type", person.get("kind"))
    _add(actor, "sortorder", person.get("order"))
    _add(actor, "thumb", person.get("thumb"))


def _add_actors(
    root: ET.Element,
    metadata: Mapping[str, Any],
    *,
    allowed: set[str] | None = None,
) -> None:
    for person in _people(metadata):
        if allowed is not None and person.get("kind") not in allowed:
            continue
        _add_actor(root, person)


def _names_by_kind(metadata: Mapping[str, Any], kind: str) -> list[str]:
    names: list[str] = []
    for person in _people(metadata):
        if person.get("kind") == kind:
            name = _text(person.get("name"))
            if name and name not in names:
                names.append(name)
    return names


def _add_episodeguide(root: ET.Element, tvdb_id: str | None) -> None:
    if tvdb_id is None:
        return
    node = ET.SubElement(root, "episodeguide")
    url = ET.SubElement(node, "url", {"cache": f"{tvdb_id}.xml"})
    url.text = (
        "http://www.thetvdb.com/api/"
        f"{_TVDB_EPISODE_GUIDE_KEY}/series/{tvdb_id}/all/zh-cn.zip"
    )


def _add_common_minimal(root: ET.Element, metadata: Mapping[str, Any]) -> None:
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "year", metadata.get("year"))
    _add(
        root,
        "premiered",
        metadata.get("premiered")
        or metadata.get("first_air_date")
        or metadata.get("release_date"),
    )
    _add(root, "rating", metadata.get("rating"))
    _add(root, "plot", metadata.get("overview"))
    for id_type, value, is_default in _unique_ids(metadata):
        element = ET.SubElement(root, "uniqueid", {"type": id_type})
        if is_default:
            element.set("default", "true")
        element.text = value


def movie_nfo(
    metadata: Mapping[str, Any],
    *,
    style: str = "emby_full",
    now: datetime | None = None,
) -> str:
    """Render a ``<movie>`` NFO from a movie item's metadata payload."""
    root = ET.Element("movie")
    if style == "kodi_minimal":
        _add_common_minimal(root, metadata)
        return _serialize(root)

    ids = _external_ids(metadata)
    _add(root, "plot", metadata.get("overview"))
    _add(root, "outline", metadata.get("overview"))
    _add(root, "lockdata", _bool(False))
    _add(root, "dateadded", _dateadded(now))
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "originallanguage", metadata.get("original_language"))
    _add(root, "rating", metadata.get("rating"))
    _add(root, "year", metadata.get("year"))
    _add(root, "mpaa", metadata.get("content_rating"))
    _add(root, "imdb_id", ids.get("imdb"))
    _add(root, "tmdbid", ids.get("tmdb"))
    _add(root, "premiered", metadata.get("release_date"))
    _add(root, "releasedate", metadata.get("release_date"))
    _add(root, "runtime", metadata.get("runtime_minutes"))
    _add_many(root, "genre", metadata.get("genres"))
    _add_many(root, "studio", metadata.get("studios"))
    _add_many(root, "tag", metadata.get("keywords"))
    _add_actors(root, metadata)
    for name in _names_by_kind(metadata, "Director"):
        _add(root, "director", name)
    for name in _names_by_kind(metadata, "Writer"):
        _add(root, "writer", name)
        _add(root, "credits", name)
    _add(root, "id", ids.get("imdb") or _text(metadata.get("provider_id")))
    for id_type, value, is_default in _unique_ids(metadata):
        element = ET.SubElement(root, "uniqueid", {"type": id_type})
        if is_default:
            element.set("default", "true")
        element.text = value
    fileinfo = ET.SubElement(root, "fileinfo")
    ET.SubElement(fileinfo, "streamdetails")
    return _serialize(root)


def tvshow_nfo(
    metadata: Mapping[str, Any],
    *,
    style: str = "emby_full",
    now: datetime | None = None,
) -> str:
    """Render a ``<tvshow>`` NFO from a tv item's metadata payload."""
    root = ET.Element("tvshow")
    if style == "kodi_minimal":
        _add_common_minimal(root, metadata)
        return _serialize(root)

    ids = _external_ids(metadata)
    _add(root, "plot", metadata.get("overview"))
    _add(root, "outline", metadata.get("overview"))
    _add(root, "lockdata", _bool(False))
    _add(root, "dateadded", _dateadded(now))
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "originallanguage", metadata.get("original_language"))
    _add(root, "rating", metadata.get("rating"))
    _add(root, "year", metadata.get("year"))
    _add(root, "mpaa", metadata.get("content_rating"))
    _add(root, "imdb_id", ids.get("imdb"))
    _add(root, "tmdbid", ids.get("tmdb"))
    _add(root, "premiered", metadata.get("first_air_date"))
    _add(root, "releasedate", metadata.get("first_air_date"))
    _add(root, "enddate", metadata.get("last_air_date"))
    _add(root, "runtime", 0)
    _add_many(root, "genre", metadata.get("genres"))
    _add_many(root, "studio", metadata.get("networks"))
    _add_many(root, "studio", metadata.get("studios"))
    _add_many(root, "tag", metadata.get("keywords"))
    _add_flat_ids_tail(root, ids)
    _add_actors(root, metadata)
    _add(root, "id", ids.get("tvdb") or _text(metadata.get("provider_id")))
    for id_type, value, is_default in _unique_ids(metadata):
        element = ET.SubElement(root, "uniqueid", {"type": id_type})
        if is_default:
            element.set("default", "true")
        element.text = value
    _add_episodeguide(root, ids.get("tvdb"))
    _add(root, "season", -1)
    _add(root, "episode", -1)
    _add(root, "status", metadata.get("status"))
    return _serialize(root)


def _add_flat_ids_tail(root: ET.Element, ids: Mapping[str, str]) -> None:
    """tvshow order places tvrage/tvdb after tags (per the sample)."""
    _add(root, "tvrageid", ids.get("tvrage"))
    _add(root, "tvdbid", ids.get("tvdb"))


def season_nfo(
    metadata: Mapping[str, Any],
    *,
    style: str = "emby_full",
    now: datetime | None = None,
) -> str:
    """Render a ``<season>`` NFO for one season of a tv item."""
    root = ET.Element("season")
    number = metadata.get("season")
    if style == "kodi_minimal":
        _add(root, "seasonnumber", number)
        _add(root, "title", metadata.get("title"))
        return _serialize(root)

    title = _text(metadata.get("title")) or f"第 {number} 季"
    air_date = _text(metadata.get("air_date"))
    _add(root, "plot", metadata.get("overview"))
    _add(root, "outline", metadata.get("overview"))
    _add(root, "lockdata", _bool(False))
    _add(root, "dateadded", _dateadded(now))
    _add(root, "title", title)
    _add(root, "year", metadata.get("year") or _year_of(air_date))
    _add(root, "tvdbid", metadata.get("tvdb_id"))
    _add(root, "tmdbid", metadata.get("tmdb_id"))
    _add(root, "premiered", air_date)
    _add(root, "releasedate", air_date)
    ET.SubElement(root, "studio")
    _add_actors(root, metadata)
    _add(root, "seasonnumber", number)
    return _serialize(root)


def episode_nfo(
    metadata: Mapping[str, Any],
    *,
    showtitle: str | None = None,
    style: str = "emby_full",
    now: datetime | None = None,
) -> str:
    """Render an ``<episodedetails>`` NFO from an episode item's payload."""
    root = ET.Element("episodedetails")
    if style == "kodi_minimal":
        _add(root, "title", metadata.get("title"))
        _add(root, "season", metadata.get("season"))
        _add(root, "episode", metadata.get("episode"))
        _add(root, "aired", metadata.get("air_date") or metadata.get("aired"))
        _add(root, "plot", metadata.get("overview") or metadata.get("plot"))
        return _serialize(root)

    ids = _external_ids(metadata)
    air_date = _text(metadata.get("air_date") or metadata.get("aired"))
    _add(root, "plot", metadata.get("overview"))
    _add(root, "lockdata", _bool(False))
    _add(root, "dateadded", _dateadded(now))
    _add(root, "title", metadata.get("title"))
    _add(root, "originaltitle", metadata.get("original_title"))
    _add(root, "showtitle", showtitle)
    _add(root, "season", metadata.get("season"))
    _add(root, "episode", metadata.get("episode"))
    _add(root, "aired", air_date)
    _add(root, "year", metadata.get("year") or _year_of(air_date))
    _add(root, "rating", metadata.get("rating"))
    _add(root, "mpaa", metadata.get("content_rating"))
    _add(root, "imdb_id", ids.get("imdb"))
    _add(root, "tvdbid", ids.get("tvdb"))
    _add(root, "tmdbid", ids.get("tmdb"))
    _add(root, "tvrageid", ids.get("tvrage"))
    for name in _names_by_kind(metadata, "Director"):
        _add(root, "director", name)
    for name in _names_by_kind(metadata, "Writer"):
        _add(root, "writer", name)
        _add(root, "credits", name)
    ET.SubElement(root, "studio")
    _add_actors(root, metadata, allowed={"Actor", "GuestStar"})
    fileinfo = ET.SubElement(root, "fileinfo")
    ET.SubElement(fileinfo, "streamdetails")
    for id_type, value, is_default in _unique_ids(metadata):
        element = ET.SubElement(root, "uniqueid", {"type": id_type})
        if is_default:
            element.set("default", "true")
        element.text = value
    return _serialize(root)
