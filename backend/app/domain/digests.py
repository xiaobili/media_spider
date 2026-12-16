"""Canonical content comparison for generated text and written bytes."""

import hashlib
import re

# Volatile timestamp stamped into generated NFO files on every render.
_DATEADDED = re.compile(r"<dateadded>.*?</dateadded>")


def canonical_text(content: str) -> str:
    """Text with volatile generated markup removed for equivalence checks."""
    return _DATEADDED.sub("", content)


def canonical_text_digest(content: str) -> str:
    return hashlib.sha256(canonical_text(content).encode("utf-8")).hexdigest()


def text_content_matches(existing: bytes, content: str) -> bool:
    """Compare bytes already written with generated text, ignoring ``dateadded``."""
    if existing == content.encode("utf-8"):
        return True
    try:
        current = existing.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return canonical_text(current) == canonical_text(content)
