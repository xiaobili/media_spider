"""CLI tests for auto-gated planning (M5 Task 5)."""

import json
import sqlite3
from pathlib import Path

from app.cli import app
from typer.testing import CliRunner


def _invoke(args: list[str], env: dict[str, str]):
    return CliRunner().invoke(app, args, env=env)


def _json_line(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def _prepare(tmp_path: Path, monkeypatch) -> tuple[dict[str, str], Path, Path]:
    data_dir = tmp_path / "data"
    media = tmp_path / "media"
    (media / "Movies" / "泥面人").mkdir(parents=True)
    (media / "Movies" / "泥面人" / "1080p.mkv").write_bytes(b"video")
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-m5-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env, media, data_dir / "mediaspider.db"


def _add_library(
    env: dict[str, str], media: Path, db_path: Path, *, apply_policy: str
) -> str:
    endpoint = _invoke(
        ["endpoint-add", "--name", "local", "--base-url", str(media)], env
    )
    assert endpoint.exit_code == 0, endpoint.output
    endpoint_id = _json_line(endpoint.stdout)["id"]
    library = _invoke(
        [
            "library-add",
            "--name",
            "Movies",
            "--endpoint",
            endpoint_id,
            "--root-path",
            "/Movies",
            "--media-type",
            "movie",
            "--apply-policy",
            apply_policy,
            "--auto-threshold",
            "90",
            "--review-threshold",
            "60",
        ],
        env,
    )
    assert library.exit_code == 0, library.output
    return _json_line(library.stdout)["id"]


def _promote_item(db_path: Path) -> None:
    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE media_items SET status='matched', confidence=95, "
            "metadata_json='{\"title\": \"泥面人\", \"year\": 2026}'"
        )
        connection.commit()
    finally:
        connection.close()


def test_cli_plan_auto_applies_high_confidence(tmp_path: Path, monkeypatch) -> None:
    env, media, db_path = _prepare(tmp_path, monkeypatch)
    library_id = _add_library(env, media, db_path, apply_policy="auto")
    scan = _invoke(["run", "--library", library_id], env)
    assert scan.exit_code == 0, scan.output
    _promote_item(db_path)

    planned = _invoke(["plan", "--library", library_id], env)

    assert planned.exit_code == 0, planned.output
    payload = _json_line(planned.stdout)
    assert payload["auto_apply"] == "started"
    assert payload["status"] in {"applied", "partially_applied"}
    assert payload["stats"]["auto"] >= 1
    assert (media / "Movies" / "泥面人 (2026)" / "泥面人 (2026).mkv").exists()


def test_cli_plan_review_all_does_not_apply(tmp_path: Path, monkeypatch) -> None:
    env, media, db_path = _prepare(tmp_path, monkeypatch)
    library_id = _add_library(env, media, db_path, apply_policy="review_all")
    scan = _invoke(["run", "--library", library_id], env)
    assert scan.exit_code == 0, scan.output
    _promote_item(db_path)

    planned = _invoke(["plan", "--library", library_id], env)

    assert planned.exit_code == 0, planned.output
    payload = _json_line(planned.stdout)
    assert payload["auto_apply"] == "none"
    assert payload["status"] == "planned"
    assert (media / "Movies" / "泥面人" / "1080p.mkv").exists()
