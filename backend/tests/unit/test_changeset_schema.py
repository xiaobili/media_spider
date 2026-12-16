import pytest
from app.domain.changeset import (
    DeleteInverse,
    InvalidInverseError,
    MkdirPayload,
    MoveInverse,
    MovePayload,
    NoneInverse,
    RestoreBackupInverse,
    RmdirInverse,
    TargetLocation,
    TargetRef,
    UploadPayload,
    WriteTextPayload,
    inverse_to_dict,
    parse_inverse,
    parse_payload,
)
from app.domain.digests import canonical_text_digest
from pydantic import ValidationError


def test_write_text_payload_roundtrip_and_validation():
    payload = parse_payload(
        "write_text",
        {
            "target": {"endpoint_id": "ep", "root_path": "/TV"},
            "content": "<x/>",
            "content_sha256": canonical_text_digest("<x/>"),
            "reason": "生成 NFO",
        },
    )
    assert isinstance(payload, WriteTextPayload)
    assert payload.target == TargetRef(endpoint_id="ep", root_path="/TV")
    assert payload.enabled is True
    assert payload.gate is None
    assert parse_payload("write_text", dict(payload.model_dump())) == payload
    with pytest.raises(ValidationError):
        parse_payload("write_text", {"target": {"endpoint_id": "ep", "root_path": "/TV"}})


def test_payload_models_keep_unknown_legacy_fields():
    raw = {
        "target": {"endpoint_id": "ep", "root_path": "/TV"},
        "reason": "整理",
        "enabled": False,
        "gate": "review",
        "source": {"endpoint_id": "lib", "root_path": "/media"},
        "gate_status": "matched",
        "backup": "if_exists",
    }
    mkdir = parse_payload("mkdir", raw)
    assert isinstance(mkdir, MkdirPayload)
    assert mkdir.gate == "review"
    assert mkdir.enabled is False
    dumped = mkdir.model_dump()
    assert dumped["gate_status"] == "matched"
    assert dumped["backup"] == "if_exists"
    assert parse_payload("mkdir", dumped) == mkdir


def test_move_payload_parses_rename_and_move():
    raw = {
        "target": {"endpoint_id": "ep", "root_path": "/TV"},
        "source": {"endpoint_id": "ep2", "root_path": "/inbox"},
        "source_size": 100,
        "source_mtime_ms": 1234,
        "reason": "重命名",
    }
    for kind in ("rename", "move"):
        payload = parse_payload(kind, raw)
        assert isinstance(payload, MovePayload)
        assert payload.source == TargetRef(endpoint_id="ep2", root_path="/inbox")
        assert payload.source_size == 100
        assert payload.source_mtime_ms == 1234
        assert parse_payload(kind, payload.model_dump()) == payload


def test_upload_payload_optional_source_fields():
    payload = parse_payload(
        "upload",
        {
            "target": {"endpoint_id": "ep", "root_path": "/TV"},
            "source_url": "https://example.test/poster.jpg",
            "local_path": None,
        },
    )
    assert isinstance(payload, UploadPayload)
    assert payload.source_url == "https://example.test/poster.jpg"
    assert payload.local_path is None


def test_parse_payload_rejects_unknown_kind_and_bad_gate():
    valid_target = {"endpoint_id": "ep", "root_path": "/TV"}
    with pytest.raises(ValidationError):
        parse_payload("future", {"target": valid_target})
    with pytest.raises(ValidationError):
        parse_payload("mkdir", {"target": valid_target, "gate": "surely"})
    with pytest.raises(ValidationError):
        parse_payload("mkdir", {})


def test_inverse_requires_location_and_rejects_unknown():
    d = parse_inverse(
        {
            "kind": "delete",
            "target": {"endpoint_id": "ep", "root_path": "/TV", "path": "/a"},
            "size": 5,
            "mtime_ms": None,
        }
    )
    assert isinstance(d, DeleteInverse) and d.target.path == "/a"
    with pytest.raises(InvalidInverseError):
        parse_inverse({"kind": "future"})
    with pytest.raises(InvalidInverseError):
        parse_inverse(None)


def test_inverse_roundtrip_all_kinds():
    loc_a = TargetLocation(endpoint_id="ep", root_path="/TV", path="/a")
    loc_b = TargetLocation(endpoint_id="ep", root_path="/TV", path="/b")
    cases = [
        MoveInverse(original_source=loc_a, original_target=loc_b),
        DeleteInverse(target=loc_a, size=12, mtime_ms=99),
        DeleteInverse(target=loc_a, size=None, mtime_ms=None),
        RestoreBackupInverse(
            target=loc_a, backup_id="bak_1", backup_sha256="a" * 64
        ),
        RmdirInverse(directory=TargetLocation(endpoint_id="ep", root_path="/TV", path="/dir")),
        NoneInverse(),
    ]
    for inverse in cases:
        data = inverse_to_dict(inverse)
        assert data["kind"] == inverse.kind
        assert parse_inverse(data) == inverse


def test_parse_inverse_rejects_malformed_shapes():
    malformed = [
        {"kind": "move", "source": "/a", "target": "/b"},
        {"kind": "move", "original_source": {"endpoint_id": "ep", "root_path": "/TV"}},
        {"kind": "delete", "target": {"endpoint_id": "ep", "root_path": "/TV"}},
        {
            "kind": "restore_backup",
            "target": {"endpoint_id": "ep", "root_path": "/TV", "path": "/a"},
        },
        {"kind": "rmdir"},
        ["not", "a", "mapping"],
        {"kind": 3},
        {},
    ]
    for raw in malformed:
        with pytest.raises(InvalidInverseError):
            parse_inverse(raw)  # type: ignore[arg-type]
