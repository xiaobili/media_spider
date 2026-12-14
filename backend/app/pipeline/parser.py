"""Filename / directory-structure parser.

Guessit is used as a semantic extractor, not as the source of truth: layout
detection, directory-derived titles and numeric fallbacks follow the M0
findings in ``docs/m0/guessit-*.md``.
"""

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath
from typing import Any

from guessit import guessit

from app.core.paths import normalize_logical_path
from app.domain.enums import EpisodeKind, Layout, MediaType

_SEASON_TOKEN_RE = re.compile(
    r"^(?:season[\s._-]*0?(\d{1,2})|s0?(\d{1,2})"
    r"|第\s*(\d{1,2}|[零一二两三四五六七八九十]{1,3})\s*季)$",
    re.IGNORECASE,
)
_SEASON_TOKEN_PREFIX_RE = re.compile(
    r"^(?:season[\s._-]*0?(\d{1,2})|s0?(\d{1,2})"
    r"|第\s*(\d{1,2}|[零一二两三四五六七八九十]{1,3})\s*季)"
    r"(?=\s|[\s._\-\[\]【】\(\)]|$)",
    re.IGNORECASE,
)
_BRACKET_GROUP_RE = re.compile(r"[【\[\(]([^】\]\)]*)[】\]\)]")
_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_LEADING_EPISODE_RE = re.compile(r"^\s*\[?(\d{1,4})(?:v\d+)?\]?(?:\D|$)")
_CN_EPISODE_RE = re.compile(r"第\s*(\d{1,4})\s*[话話集]")
_EPISODE_MARKER_RE = re.compile(r"\b(?:e|ep)\s*0*(\d{1,4})\b", re.IGNORECASE)
_FIRST_BRACKET_RE = re.compile(r"^\[([^\]]+)\]")

_SUBTITLE_PATTERNS: tuple[tuple[str, str], ...] = (
    ("中英字幕", r"中英字幕"),
    ("简繁日内封字幕", r"简繁日内封字幕"),
    ("简日双语", r"简日双语"),
    ("中文字幕", r"中文字幕"),
    ("内封", r"内封"),
    ("内嵌", r"内嵌"),
    ("CHS", r"(?<![A-Za-z])CHS(?![A-Za-z])"),
    ("CHT", r"(?<![A-Za-z])CHT(?![A-Za-z])"),
    ("JPSC", r"(?<![A-Za-z])JPSC(?![A-Za-z])"),
    ("ASSx2", r"ASS\s*[x×]\s*\d+"),
)

_TAG_MARKERS = (
    "字幕",
    "双语",
    "内封",
    "内嵌",
    "chs",
    "cht",
    "jpsc",
    "ass",
    "1080p",
    "2160p",
    "4k",
    "hdr",
    "杜比",
    "remux",
    "web-dl",
)

_SEASON_DIR_DECORATION_MARKERS = (
    *_TAG_MARKERS,
    "典藏",
    "收藏",
    "完整版",
    "未删",
    "无删",
    "导演剪",
    "加长",
)

_SPECIAL_PATTERNS: tuple[tuple[EpisodeKind, re.Pattern[str]], ...] = (
    (EpisodeKind.OP, re.compile(r"(?<!\w)NCOP(?:\s*0*(\d{1,4}))?", re.IGNORECASE)),
    (EpisodeKind.ED, re.compile(r"(?<!\w)NCED(?:\s*0*(\d{1,4}))?", re.IGNORECASE)),
    (EpisodeKind.SPECIAL, re.compile(
        r"(?<!\w)(?:SP|特别篇|特別篇)\s*0*(\d{1,4})?", re.IGNORECASE
    )),
    (EpisodeKind.OVA, re.compile(r"(?<!\w)OVA\s*0*(\d{1,4})?", re.IGNORECASE)),
    (EpisodeKind.OAD, re.compile(r"(?<!\w)OAD\s*0*(\d{1,4})?", re.IGNORECASE)),
    (EpisodeKind.OP, re.compile(r"(?<!\w)OP\s*0*(\d{1,4})(?!\w)", re.IGNORECASE)),
    (EpisodeKind.ED, re.compile(r"(?<!\w)ED\s*0*(\d{1,4})(?!\w)", re.IGNORECASE)),
)


@dataclass(frozen=True, slots=True)
class ParsedFile:
    source_path: str
    layout: Layout
    title: str
    original_title: str | None = None
    year: int | None = None
    season: int | None = None
    episode_start: int | None = None
    episode_end: int | None = None
    resolution: str | None = None
    source: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    release_group: str | None = None
    subtitle_tags: tuple[str, ...] = ()
    dynamic_range: str | None = None
    episode_kind: EpisodeKind = EpisodeKind.REGULAR
    ignored: bool = False
    ignore_reason: str | None = None
    warnings: tuple[str, ...] = ()


def _normalize_text(text: str) -> str:
    value = unicodedata.normalize("NFC", text)
    # Cloud drives hide zero-width joiners/spaces inside otherwise plain
    # names (``0<ZWSP>1.mp4`` renders as ``01.mp4``). They carry no semantic
    # meaning, and leaving them in splits digit runs so the episode fallback
    # only sees the first digit. Strip every format character before parsing.
    value = "".join(char for char in value if unicodedata.category(char) != "Cf")
    value = re.sub(r"[丨｜~～]", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def _nfkc(text: str) -> str:
    return unicodedata.normalize("NFKC", _normalize_text(text))


def _segments(relative_path: str) -> list[str]:
    normalized = normalize_logical_path(relative_path)
    return [segment for segment in normalized.split("/") if segment]


def _season_number(value: str) -> int | None:
    if value.isdigit():
        return int(value)
    text = value.replace("两", "二")
    if not text:
        return None
    if "十" in text:
        if text.count("十") != 1:
            return None
        tens, _, ones = text.partition("十")
        if len(tens) > 1 or len(ones) > 1:
            return None
        if (tens and tens not in _CN_DIGITS) or (ones and ones not in _CN_DIGITS):
            return None
        tens_value = _CN_DIGITS[tens] if tens else 1
        return tens_value * 10 + (_CN_DIGITS[ones] if ones else 0)
    if any(char not in _CN_DIGITS for char in text):
        return None
    return int("".join(str(_CN_DIGITS[char]) for char in text))


def _match_season(match: re.Match[str]) -> int | None:
    value = next(group for group in match.groups() if group is not None)
    return _season_number(value)


def _is_season_decoration(remainder: str) -> bool:
    text = _BRACKET_GROUP_RE.sub(" ", remainder)
    parts = [part for part in re.split(r"[\s._\-—–:：]+", text) if part]
    return all(
        any(marker in part.casefold() for marker in _SEASON_DIR_DECORATION_MARKERS)
        for part in parts
    )


def _season_from_dir(name: str) -> int | None:
    text = _nfkc(name)
    match = _SEASON_TOKEN_RE.match(text)
    if match:
        return _match_season(match)
    for content in _BRACKET_GROUP_RE.findall(text):
        match = _SEASON_TOKEN_RE.match(content.strip())
        if match:
            return _match_season(match)
    match = _SEASON_TOKEN_PREFIX_RE.match(text)
    if match and _is_season_decoration(text[match.end() :]):
        return _match_season(match)
    return None


def season_dir_index(dirs: list[str]) -> int | None:
    for index in range(len(dirs) - 1, -1, -1):
        if _season_from_dir(dirs[index]) is not None:
            return index
    return None


def detect_layout(relative_path: str, media_type: MediaType) -> Layout:
    if media_type == MediaType.MOVIE:
        return Layout.MOVIE
    dirs = _segments(relative_path)[:-1]
    if season_dir_index(dirs) is not None:
        return Layout.TV_SEASON
    if media_type == MediaType.ANIME:
        return Layout.ANIME_RELEASE
    return Layout.TV_FLAT


def _title_hint(layout: Layout, dirs: list[str]) -> str | None:
    if layout == Layout.TV_SEASON:
        index = season_dir_index(dirs)
        if index is not None and index > 0:
            return dirs[index - 1]
        return None
    if layout in (Layout.MOVIE, Layout.TV_FLAT):
        return dirs[-1] if dirs else None
    for directory in dirs:
        if not _is_generic_title(directory):
            return directory
    return None


def _is_generic_title(value: str) -> bool:
    text = _normalize_text(value)
    lowered = text.casefold()
    return (
        not text
        or _season_from_dir(text) is not None
        or lowered in {"sample", "samples", "trailers", "featurettes"}
        or bool(re.fullmatch(r"(?:\s*\[[^\]]*\])+\s*", text))
    )


def _clean_title(value: str) -> str:
    cleaned = _normalize_text(value)
    cleaned = re.sub(r"\s*[\(\[]?(?:19|20)\d{2}[\)\]]?\s*$", "", cleaned)
    cleaned = cleaned.strip(" ._-—–:：")
    return re.sub(r"\s+", " ", cleaned)


def _guess(text: str, media_type: MediaType) -> dict[str, Any]:
    if not text:
        return {}
    options: dict[str, Any] = {"type": "movie"} if media_type == MediaType.MOVIE else {}
    try:
        return dict(guessit(text, options))
    except Exception:
        return {}


def _first_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    if isinstance(value, list) and value:
        first = _first_int(value[0])
        return first
    return None


def _episode_range(value: Any) -> tuple[int | None, int | None, bool]:
    if isinstance(value, list):
        numbers = [number for item in value if (number := _first_int(item)) is not None]
        if not numbers:
            return None, None, len(value) > 1
        return min(numbers), max(numbers), len(numbers) > 1
    number = _first_int(value)
    return number, number, False


def _episode_from_name(stem: str) -> int | None:
    for pattern in (_CN_EPISODE_RE, _LEADING_EPISODE_RE, _EPISODE_MARKER_RE):
        match = pattern.search(stem)
        if match:
            return int(match.group(1))
    return None


def _episode_after_title(stem: str, title_hint: str) -> int | None:
    """Recover ``Show01``-style episodes where the title is glued to the number.

    Only the show title taken from the parent directory qualifies as prefix,
    and the suffix is limited to three digits so a four-digit year
    (``Show2024``) is not mistaken for an episode.
    """
    hint = _nfkc(title_hint)
    if not hint or not stem.startswith(hint):
        return None
    remainder = stem[len(hint) :].strip(" ._-—–:：")
    match = re.fullmatch(r"(\d{1,3})(?:v\d+)?", remainder)
    return int(match.group(1)) if match else None


def _special_episode(stem: str) -> tuple[EpisodeKind, int | None] | None:
    for kind, pattern in _SPECIAL_PATTERNS:
        match = pattern.search(stem)
        if match:
            number = int(match.group(1)) if match.group(1) else None
            return kind, number
    return None


def _resolution_from_name(stem: str) -> str | None:
    lowered = stem.casefold()
    if re.search(r"(?<!\w)8k(?!\w)", lowered):
        return "4320p"
    if re.search(r"(?<!\w)4k(?:sdr)?(?!\w)", lowered):
        return "2160p"
    return None


def _dynamic_range(text: str) -> str | None:
    lowered = text.casefold()
    if re.search(r"杜比视界|dolby\s*vision|dolbyvision", lowered):
        return "DV"
    if "hdr10+" in lowered:
        return "HDR10+"
    if re.search(r"(?<!\w)hdr(?:10)?(?!\w)", lowered):
        return "HDR"
    return None


def _subtitle_tags(text: str) -> tuple[str, ...]:
    tags: list[str] = []
    for tag, pattern in _SUBTITLE_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE) and tag not in tags:
            tags.append(tag)
    if re.search(r"双语", text) and not any("双语" in tag for tag in tags):
        tags.append("双语")
    return tuple(
        tag for tag in tags if not any(tag != other and tag in other for other in tags)
    )


def _looks_like_tag(value: str, subtitle_tags: tuple[str, ...]) -> bool:
    lowered = value.casefold()
    if value in subtitle_tags:
        return True
    return any(marker in lowered for marker in _TAG_MARKERS)


def _release_group(
    filename: str, info: dict[str, Any], subtitle_tags: tuple[str, ...]
) -> str | None:
    bracket = _FIRST_BRACKET_RE.match(filename)
    candidate: Any = bracket.group(1) if bracket else info.get("release_group")
    if not candidate:
        return None
    value = str(candidate).strip()
    if not value or _looks_like_tag(value, subtitle_tags):
        return None
    return value


def _title_from_year_or_quality(stem: str, info_title: str) -> str:
    candidate = _clean_title(stem)
    if candidate and not _YEAR_RE.fullmatch(candidate):
        return candidate
    return info_title


@lru_cache(maxsize=32768)
def parse_file(relative_path: str, media_type: MediaType) -> ParsedFile:
    # Parsing is pure and guessit is CPU-heavy (~50ms per filename). Plans
    # parse every leaf of the library, so without memoization each plan repeats
    # the full parse and generation slows down linearly with library size.
    source_path = normalize_logical_path(relative_path)
    segments = _segments(source_path)
    if not segments:
        raise ValueError("path has no file segment")

    filename = segments[-1]
    dirs = segments[:-1]
    stem = PurePosixPath(filename).stem
    normalized_stem = _nfkc(stem)
    layout = detect_layout(source_path, media_type)
    hint = _title_hint(layout, dirs)

    if layout == Layout.TV_SEASON:
        guess_input = "/".join(_nfkc(segment) for segment in segments)
    else:
        guess_input = normalized_stem
        if hint:
            guess_input = f"{_nfkc(hint)} {guess_input}"

    info = _guess(guess_input, media_type)
    guess_title = _clean_title(str(info.get("title") or ""))

    title = ""
    if hint and not _is_generic_title(hint):
        title = _clean_title(hint)
    if not title:
        title = guess_title

    warnings: list[str] = []
    if not title:
        title = _title_from_year_or_quality(stem, guess_title)
        warnings.append("title missing")

    original_title = guess_title if guess_title and guess_title != title else None
    if original_title and original_title.isdigit():
        original_title = None

    year = _first_int(info.get("year"))
    if year is None and hint:
        match = _YEAR_RE.search(hint)
        if match:
            year = int(match.group(1))

    season_from_dir = None
    season_index = season_dir_index(dirs)
    if season_index is not None:
        season_from_dir = _season_from_dir(dirs[season_index])

    guessit_season_value = info.get("season")
    season = season_from_dir or _first_int(guessit_season_value)
    if (
        season_from_dir is None
        and season is not None
        and (season >= 1900 or season == year)
    ):
        # guessit reads a year in the release path as the season when the
        # filename carries only a bare episode number (``Show (2005)/01.mp4``).
        season = None
    if isinstance(guessit_season_value, list) and len(guessit_season_value) > 1:
        warnings.append("season ambiguous")
    if season is None and layout != Layout.MOVIE:
        season = 1
        if layout == Layout.TV_SEASON:
            warnings.append("season missing")

    episode_start, episode_end, episode_ambiguous = _episode_range(info.get("episode"))
    if episode_ambiguous:
        warnings.append("episode ambiguous")
    if episode_start is None and layout != Layout.MOVIE:
        episode_start = _episode_from_name(normalized_stem)
    if episode_start is None and layout != Layout.MOVIE and hint:
        episode_start = _episode_after_title(normalized_stem, hint)
    if episode_start is not None and episode_end is None:
        episode_end = episode_start

    episode_kind = EpisodeKind.REGULAR
    ignored = False
    ignore_reason = None
    if layout != Layout.MOVIE:
        special = _special_episode(normalized_stem)
        if special is not None:
            episode_kind, special_number = special
            if episode_kind in (EpisodeKind.OP, EpisodeKind.ED):
                ignored = True
                ignore_reason = (
                    "opening" if episode_kind == EpisodeKind.OP else "ending"
                )
            else:
                season = 0
            if special_number is not None:
                episode_start = special_number
            elif episode_start is None:
                episode_start = 1
            episode_end = episode_start
            warnings.append(f"special episode: {episode_kind.value}")

    if not ignored and layout != Layout.MOVIE and episode_start is None:
        warnings.append("episode missing")

    resolution = info.get("screen_size")
    resolution = str(resolution) if resolution else _resolution_from_name(normalized_stem)

    combined_text = _nfkc(f"{filename} {'/'.join(dirs)}")
    subtitle_tags = _subtitle_tags(combined_text)
    dynamic_range = _dynamic_range(combined_text)

    source = info.get("source")
    video_codec = info.get("video_codec")
    audio_codec = info.get("audio_codec")

    return ParsedFile(
        source_path=source_path,
        layout=layout,
        title=title,
        original_title=original_title,
        year=year,
        season=season,
        episode_start=episode_start,
        episode_end=episode_end,
        resolution=resolution,
        source=str(source) if source else None,
        video_codec=str(video_codec) if video_codec else None,
        audio_codec=str(audio_codec) if audio_codec else None,
        release_group=_release_group(filename, info, subtitle_tags),
        subtitle_tags=subtitle_tags,
        dynamic_range=dynamic_range,
        episode_kind=episode_kind,
        ignored=ignored,
        ignore_reason=ignore_reason,
        warnings=tuple(warnings),
    )
