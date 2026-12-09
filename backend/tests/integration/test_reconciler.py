from app.domain.enums import Layout
from app.pipeline.parser import ParsedFile
from app.pipeline.reconciler import (
    RecordedFile,
    ScannedFile,
    reconcile,
)


def recorded(
    path: str,
    *,
    size: int | None = 100,
    mtime_ms: int | None = 1_700_000_000_000,
    hash_value: str | None = None,
    role: str = "video",
    missing_since: str | None = None,
) -> RecordedFile:
    return RecordedFile(
        id=f"file_{path}",
        item_id="item_1",
        path=path,
        role=role,
        size=size,
        mtime_ms=mtime_ms,
        hash=hash_value,
        missing_since=missing_since,
    )


def scanned(
    path: str,
    *,
    size: int = 100,
    mtime_ms: int | None = 1_700_000_000_000,
    hash_value: str | None = None,
    role: str = "video",
    is_video: bool = True,
) -> ScannedFile:
    return ScannedFile(
        path=path,
        size=size,
        mtime_ms=mtime_ms,
        hash=hash_value,
        role=role,
        is_video=is_video,
    )


def test_unchanged_path_hit() -> None:
    diff = reconcile([scanned("/Show/e01.mkv")], [recorded("/Show/e01.mkv")])

    assert [item.path for item in diff.unchanged] == ["/Show/e01.mkv"]
    assert diff.changed == () and diff.new == () and diff.missing == ()


def test_changed_path_hit() -> None:
    diff = reconcile(
        [scanned("/Show/e01.mkv", mtime_ms=2_000)],
        [recorded("/Show/e01.mkv", mtime_ms=1_000)],
    )

    assert [item.path for item in diff.changed] == ["/Show/e01.mkv"]


def test_new_file() -> None:
    diff = reconcile([scanned("/Show/e02.mkv")], [])

    assert [item.path for item in diff.new] == ["/Show/e02.mkv"]


def test_missing_file_inside_ok_directory() -> None:
    diff = reconcile(
        [],
        [recorded("/Show/e01.mkv")],
        ok_dirs=["/Show"],
    )

    assert [item.path for item in diff.missing] == ["/Show/e01.mkv"]


def test_missing_is_not_marked_under_blocked_directory() -> None:
    diff = reconcile(
        [],
        [recorded("/Show/Broken/e01.mkv")],
        ok_dirs=["/Show"],
        blocked_dirs=["/Show/Broken"],
    )

    assert diff.missing == ()


def test_missing_is_not_marked_outside_scan_scope() -> None:
    diff = reconcile([], [recorded("/Other/e01.mkv")], ok_dirs=["/Show"])

    assert diff.missing == ()


def test_external_rename_is_merged() -> None:
    diff = reconcile(
        [scanned("/Show/renamed.mkv")],
        [recorded("/Show/original.mkv")],
    )

    assert len(diff.merged) == 1
    assert diff.merged[0].old.path == "/Show/original.mkv"
    assert diff.merged[0].new.path == "/Show/renamed.mkv"
    assert diff.new == () and diff.missing == ()


def test_hash_priority_prevents_mismatch_merge() -> None:
    diff = reconcile(
        [scanned("/Show/new.mkv", hash_value="bbb")],
        [recorded("/Show/old.mkv", hash_value="aaa")],
    )

    assert diff.merged == ()
    assert [item.path for item in diff.new] == ["/Show/new.mkv"]
    assert [item.path for item in diff.missing] == ["/Show/old.mkv"]


def test_equal_hashes_merge_even_with_different_mtime() -> None:
    diff = reconcile(
        [scanned("/Show/new.mkv", mtime_ms=2_000, hash_value="same")],
        [recorded("/Show/old.mkv", mtime_ms=1_000, hash_value="same")],
    )

    assert len(diff.merged) == 1


def test_ambiguous_merge_is_abandoned() -> None:
    diff = reconcile(
        [
            scanned("/A/e01.mkv"),
            scanned("/B/e01.mkv"),
        ],
        [recorded("/Show/e01.mkv")],
    )

    assert diff.merged == ()
    assert len(diff.new) == 2
    assert len(diff.missing) == 1


def test_extension_mismatch_prevents_merge() -> None:
    diff = reconcile([scanned("/Show/new.mp4")], [recorded("/Show/old.mkv")])

    assert diff.merged == ()


def test_episode_conflict_prevents_merge() -> None:
    def parse(path: str) -> ParsedFile:
        season = 1 if "old" in path else 2
        return ParsedFile(
            source_path=path,
            layout=Layout.TV_FLAT,
            title="Show",
            season=season,
            episode_start=1,
            episode_end=1,
        )

    diff = reconcile(
        [scanned("/Show/new.mkv")],
        [recorded("/Show/old.mkv")],
        parse_fn=parse,
    )

    assert diff.merged == ()


def test_companions_follow_video_directory() -> None:
    diff = reconcile(
        [
            scanned("/New/e01.mkv"),
            scanned("/New/e01.srt", size=999, mtime_ms=9, role="subtitle", is_video=False),
        ],
        [
            recorded("/Show/e01.mkv"),
            recorded("/Show/e01.srt", size=10, role="subtitle"),
        ],
    )

    merged_old = {pair.old.path for pair in diff.merged}
    assert merged_old == {"/Show/e01.mkv", "/Show/e01.srt"}
    assert diff.new == ()
    assert diff.missing == ()
