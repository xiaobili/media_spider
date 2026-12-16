import hashlib

import pytest
from app.domain.changeset import (
    DeleteInverse,
    MoveInverse,
    NoneInverse,
    RestoreBackupInverse,
    RmdirInverse,
    TargetLocation,
    inverse_to_dict,
    parse_inverse,
)
from app.domain.digests import canonical_text_digest
from app.domain.target import TargetContext
from app.domain.values import FileInfo
from app.pipeline.execution.inverses import (
    build_delete_inverse,
    build_move_inverse,
    build_none_inverse,
    build_restore_backup_inverse,
    build_rmdir_inverse,
    target_location,
)
from app.pipeline.executor import (
    ExecutionError,
    _delete_inverse_stat_matches,
    _restored_content_digest,
)

LOCATION = TargetLocation(
    endpoint_id="ep", root_path="/TV", path="/Show/Season 01/x.nfo"
)


def test_target_location_from_context() -> None:
    context = TargetContext(endpoint_id="ep", root_path="TV")
    assert target_location(context, "/Show/x.nfo") == TargetLocation(
        endpoint_id="ep", root_path="/TV", path="/Show/x.nfo"
    )


def test_build_delete_inverse_uses_post_write_file_info() -> None:
    info = FileInfo(path="/x", size=321, mtime_ms=9876)
    inverse = build_delete_inverse(LOCATION, info)

    assert isinstance(inverse, DeleteInverse)
    assert inverse.target == LOCATION
    assert inverse.size == 321
    assert inverse.mtime_ms == 9876
    assert parse_inverse(inverse_to_dict(inverse)) == inverse


def test_build_delete_inverse_accepts_missing_file_info() -> None:
    inverse = build_delete_inverse(LOCATION, None)

    assert inverse.size is None
    assert inverse.mtime_ms is None
    assert parse_inverse(inverse_to_dict(inverse)) == inverse


def test_build_inverse_helpers_roundtrip_through_parse_inverse() -> None:
    source = TargetLocation(endpoint_id="ep", root_path="/Movies", path="/A/old.mkv")
    target = TargetLocation(
        endpoint_id="ep", root_path="/Movies", path="/A (2026)/A.mkv"
    )
    cases = [
        build_move_inverse(source, target),
        build_restore_backup_inverse(
            LOCATION, backup_id="bak_1", backup_sha256="abc"
        ),
        build_rmdir_inverse(target_location(TargetContext("ep", "/TV"), "/Show")),
        build_none_inverse(),
    ]

    assert isinstance(cases[0], MoveInverse)
    assert isinstance(cases[1], RestoreBackupInverse)
    assert isinstance(cases[2], RmdirInverse)
    assert isinstance(cases[3], NoneInverse)
    for inverse in cases:
        assert parse_inverse(inverse_to_dict(inverse)) == inverse


def test_delete_inverse_stat_matches_handles_optional_mtime() -> None:
    inverse = DeleteInverse(target=LOCATION, size=10, mtime_ms=123)
    assert _delete_inverse_stat_matches(inverse, FileInfo("/x", 10, 123))
    assert not _delete_inverse_stat_matches(inverse, FileInfo("/x", 11, 123))
    assert not _delete_inverse_stat_matches(inverse, FileInfo("/x", 10, 124))
    assert _delete_inverse_stat_matches(inverse, FileInfo("/x", 10, None))

    no_mtime = DeleteInverse(target=LOCATION, size=10, mtime_ms=None)
    assert _delete_inverse_stat_matches(no_mtime, FileInfo("/x", 10, 999))

    no_size = DeleteInverse(target=LOCATION, size=None, mtime_ms=None)
    assert not _delete_inverse_stat_matches(no_size, FileInfo("/x", 0, None))


def test_restored_content_digest_uses_kind_specific_hash() -> None:
    text = "<movie><title>x</title><dateadded>2026-01-01</dateadded></movie>"
    assert _restored_content_digest("write_text", text.encode("utf-8")) == (
        canonical_text_digest(text)
    )
    assert _restored_content_digest("upload", b"abc") == hashlib.sha256(
        b"abc"
    ).hexdigest()
    with pytest.raises(ExecutionError):
        _restored_content_digest("write_text", b"\xff\xfe")
