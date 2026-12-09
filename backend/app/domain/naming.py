"""Naming templates: Jinja2 rendering plus filename/path sanitization."""

import re
import unicodedata
from collections.abc import Mapping
from functools import lru_cache
from typing import Any

from jinja2 import StrictUndefined
from jinja2.sandbox import SandboxedEnvironment

from app.core.paths import InvalidPathError, normalize_logical_path
from app.domain.enums import MediaType

MAX_SEGMENT_LENGTH = 120
_ILLEGAL_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_TRAILING_RE = re.compile(r"[ .]+$")

DEFAULT_MOVIE_TEMPLATE = (
    "{% if year %}{{ title }} ({{ year }})/{{ title }} ({{ year }}){{ ext }}"
    "{% else %}{{ title }}/{{ title }}{{ ext }}{% endif %}"
)
DEFAULT_TV_TEMPLATE = (
    '{{ title }}/Season {{ "%02d"|format(season) }}/'
    '{{ title }} - S{{ "%02d"|format(season) }}E{{ "%02d"|format(episode) }}'
    '{% if episode_end and episode_end != episode %}'
    '-E{{ "%02d"|format(episode_end) }}{% endif %}{{ ext }}'
)
DEFAULT_ANIME_TEMPLATE = (
    '{{ title }}/Season {{ "%02d"|format(season) }}/'
    '{{ title }} - S{{ "%02d"|format(season) }}E{{ "%02d"|format(episode) }}'
    '{% if episode_end and episode_end != episode %}'
    '-E{{ "%02d"|format(episode_end) }}{% endif %}'
    '{% if episode_title %} - {{ episode_title }}{% endif %}{{ ext }}'
)

DEFAULT_TEMPLATES: dict[MediaType, str] = {
    MediaType.MOVIE: DEFAULT_MOVIE_TEMPLATE,
    MediaType.TV: DEFAULT_TV_TEMPLATE,
    MediaType.ANIME: DEFAULT_ANIME_TEMPLATE,
}

DEFAULT_TEMPLATE_NAMES: dict[MediaType, str] = {
    MediaType.MOVIE: "默认电影模板",
    MediaType.TV: "默认剧集模板",
    MediaType.ANIME: "默认动漫模板",
}


class NamingError(ValueError):
    pass


def _finalize(value: Any) -> Any:
    return "" if value is None else value


_ENV = SandboxedEnvironment(
    autoescape=False,
    undefined=StrictUndefined,
    finalize=_finalize,
)


@lru_cache(maxsize=128)
def _compile(template_text: str) -> Any:
    return _ENV.from_string(template_text)


def validate_template(template_text: str) -> None:
    try:
        _compile(template_text)
    except Exception as exc:
        raise NamingError(f"模板语法无效: {exc}") from exc


def render_template(template_text: str, context: Mapping[str, Any]) -> str:
    try:
        return str(_compile(template_text).render(**context))
    except Exception as exc:
        raise NamingError(f"模板渲染失败: {exc}") from exc


def sanitize_variable(value: str) -> str:
    normalized = unicodedata.normalize("NFC", value)
    return _TRAILING_RE.sub("", _ILLEGAL_RE.sub("_", normalized))


def _split_extension(segment: str) -> tuple[str, str]:
    if "." not in segment:
        return segment, ""
    stem, _, extension = segment.rpartition(".")
    if not stem or len(extension) > 10:
        return segment, ""
    return stem, "." + extension


def _truncate_segment(segment: str) -> str:
    if len(segment) <= MAX_SEGMENT_LENGTH:
        return segment
    stem, extension = _split_extension(segment)
    allowed = MAX_SEGMENT_LENGTH - len(extension)
    if allowed <= 0:
        return segment[:MAX_SEGMENT_LENGTH]
    truncated = _TRAILING_RE.sub("", stem[:allowed])
    return (truncated or "_") + extension


def _sanitize_segment(segment: str) -> str:
    normalized = unicodedata.normalize("NFC", segment)
    cleaned = _ILLEGAL_RE.sub("_", normalized)
    cleaned = _TRAILING_RE.sub("", cleaned.lstrip(" "))
    if not cleaned:
        cleaned = "_"
    return _truncate_segment(cleaned)


def sanitize_relative_path(rendered: str) -> str:
    normalized = unicodedata.normalize("NFC", rendered)
    parts = [
        part
        for part in normalized.replace("\\", "/").split("/")
        if part not in ("", ".")
    ]
    if not parts:
        raise NamingError("模板输出为空路径")
    segments = [_sanitize_segment(part) for part in parts]
    try:
        return normalize_logical_path("/" + "/".join(segments))
    except InvalidPathError as exc:
        raise NamingError(f"模板输出路径非法: {exc}") from exc


def render_with_fallback(
    template_text: str, fallback_template: str, context: Mapping[str, Any]
) -> tuple[str, str | None]:
    try:
        return sanitize_relative_path(render_template(template_text, context)), None
    except NamingError as exc:
        try:
            fallback = sanitize_relative_path(
                render_template(fallback_template, context)
            )
        except NamingError as fallback_exc:
            raise NamingError(f"默认模板渲染失败: {fallback_exc}") from fallback_exc
        return fallback, f"模板渲染失败，已回退默认模板: {exc}"
