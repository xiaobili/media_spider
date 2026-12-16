from app.core.paths import normalize_logical_path
from app.domain.target import TargetContext, TargetKey, target_key_for
from app.domain.values import FileInfo, compute_fingerprint, content_key
from app.pipeline.planning.models import OperationDraft


def test_file_info_is_frozen() -> None:
    info = FileInfo(path="/TV/Show/e01.mkv", size=100, mtime_ms=1700000000000)

    assert info.hash is None
    assert info.is_dir is False


def test_fingerprint_is_deterministic() -> None:
    first = compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 100, 1700000000000)
    second = compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 100, 1700000000000)

    assert first == second
    assert len(first) == 64


def test_fingerprint_changes_with_every_component() -> None:
    base = compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 100, 1700000000000)

    assert base != compute_fingerprint("lib_2", "/TV/Show/e01.mkv", 100, 1700000000000)
    assert base != compute_fingerprint("lib_1", "/TV/Show/e02.mkv", 100, 1700000000000)
    assert base != compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 101, 1700000000000)
    assert base != compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 100, 1700000000001)


def test_fingerprint_uses_normalized_path() -> None:
    assert compute_fingerprint(
        "lib_1", normalize_logical_path("/TV/Show/e01.mkv"), 100, 1
    ) == compute_fingerprint("lib_1", "/TV/Show/e01.mkv", 100, 1)


def test_content_key_prefers_hash() -> None:
    key = content_key(size=100, mtime_ms=123, hash_value="abc", basename="a.mkv")

    assert key == "sha256:abc"


def test_content_key_falls_back_to_size_and_mtime() -> None:
    assert content_key(size=100, mtime_ms=123) == "size:100|mtime:123"


def test_content_key_falls_back_to_size_and_basename() -> None:
    assert content_key(size=100, mtime_ms=None, basename="a.mkv") == "size:100|name:a.mkv"


def test_target_key_for_resolves_draft_target_and_source_contexts() -> None:
    default = TargetContext("ep-main", "/Movies")
    draft = OperationDraft(
        kind="move",
        item_id=None,
        role=None,
        source_path="/A/old.mkv",
        target_path="/B/new.mkv",
        payload={
            "source": {"endpoint_id": "ep-mirror", "root_path": "/Mirror"},
            "target": {"endpoint_id": "ep-strm", "root_path": "/STRM"},
        },
    )

    assert target_key_for(draft, default) == TargetKey(
        "ep-strm", "/STRM", "/B/new.mkv"
    )
    assert target_key_for(draft, default, source=True) == TargetKey(
        "ep-mirror", "/Mirror", "/A/old.mkv"
    )


def test_target_key_for_falls_back_to_default_context() -> None:
    default = TargetContext("ep-main", "/Movies")
    draft = OperationDraft(
        kind="move",
        item_id=None,
        role=None,
        source_path="/A/old.mkv",
        target_path="/B/new.mkv",
        payload={},
    )

    assert target_key_for(draft, default) == TargetKey(
        "ep-main", "/Movies", "/B/new.mkv"
    )
    assert target_key_for(draft, default, source=True) == TargetKey(
        "ep-main", "/Movies", "/A/old.mkv"
    )
