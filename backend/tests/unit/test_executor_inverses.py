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
