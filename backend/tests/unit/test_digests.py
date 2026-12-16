from app.domain.digests import (
    canonical_text,
    canonical_text_digest,
    text_content_matches,
)


def test_canonical_digest_ignores_dateadded_only():
    a = "<movie><dateadded>2026-01-01</dateadded><title>X</title></movie>"
    b = "<movie><dateadded>2026-02-02</dateadded><title>X</title></movie>"
    assert canonical_text_digest(a) == canonical_text_digest(b)
    assert canonical_text_digest(a) != canonical_text_digest("<movie><title>Y</title></movie>")
    assert text_content_matches(a.encode(), b)


def test_canonical_text_strips_every_dateadded_element():
    content = (
        "<movie><dateadded>2026-01-01</dateadded>"
        "<title>X</title><dateadded>z</dateadded></movie>"
    )
    assert canonical_text(content) == "<movie><title>X</title></movie>"


def test_text_content_matches_handles_identical_and_invalid_utf8():
    assert text_content_matches("内容".encode(), "内容")
    assert not text_content_matches(b"\xff\xfe", "内容")
    assert not text_content_matches(
        b"<movie><title>X</title></movie>",
        "<movie><title>Y</title></movie>",
    )


def test_text_content_matches_ignores_dateadded_after_decode():
    existing = (
        b"<movie>\n  <dateadded>2026-01-01 00:00:00</dateadded>\n"
        b"  <title>X</title>\n</movie>\n"
    )
    incoming = (
        "<movie>\n  <dateadded>2026-05-05 12:30:00</dateadded>\n"
        "  <title>X</title>\n</movie>\n"
    )
    assert text_content_matches(existing, incoming)
