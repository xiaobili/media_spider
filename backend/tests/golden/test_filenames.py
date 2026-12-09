from enum import Enum
from pathlib import Path
from typing import Any

import pytest
import yaml
from app.domain.enums import MediaType
from app.pipeline.parser import parse_file

GOLDEN_DIR = Path(__file__).parent / "filenames"


def _load(name: str) -> list[dict[str, Any]]:
    with (GOLDEN_DIR / name).open(encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def _entries() -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for name in ("movies.yml", "tv.yml", "anime.yml"):
        entries.extend(_load(name))
    return entries


@pytest.mark.parametrize("entry", _entries(), ids=lambda item: item["path"])
def test_golden_filename(entry: dict[str, Any]) -> None:
    parsed = parse_file(entry["path"], MediaType(entry["media_type"]))

    for key, expected in entry["expected"].items():
        actual = getattr(parsed, key)
        if isinstance(actual, Enum):
            actual = actual.value
        elif key in ("subtitle_tags", "warnings"):
            actual = list(actual)
        assert actual == expected, f"{entry['path']} -> {key}: {actual!r} != {expected!r}"
