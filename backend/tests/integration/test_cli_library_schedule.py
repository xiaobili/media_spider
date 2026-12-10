"""CLI library schedule configuration tests (M6 Task 6)."""

import json
from pathlib import Path

from app.cli import app
from typer.testing import CliRunner


def _invoke(args: list[str], env: dict[str, str]):
    return CliRunner().invoke(app, args, env=env)


def _json_line(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def _env(tmp_path: Path, monkeypatch) -> dict[str, str]:
    env = {
        "MEDIASPIDER_DATA_DIR": str(tmp_path / "data"),
        "MEDIASPIDER_SECRET_KEY": "cli-m6-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return env


def _endpoint(env: dict[str, str], media: Path) -> str:
    media.mkdir(parents=True, exist_ok=True)
    result = _invoke(
        ["endpoint-add", "--name", "local", "--base-url", str(media)], env
    )
    assert result.exit_code == 0, result.output
    return _json_line(result.stdout)["id"]


def test_cli_library_add_interval_schedule(tmp_path: Path, monkeypatch) -> None:
    env = _env(tmp_path, monkeypatch)
    endpoint_id = _endpoint(env, tmp_path / "media")

    result = _invoke(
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
            "--schedule-enabled",
            "--schedule-mode",
            "interval",
            "--interval-minutes",
            "15",
        ],
        env,
    )

    assert result.exit_code == 0, result.output
    assert _json_line(result.stdout)["schedule"] == {
        "enabled": True,
        "mode": "interval",
        "interval_minutes": 15,
        "cron": None,
    }


def test_cli_library_add_cron_schedule(tmp_path: Path, monkeypatch) -> None:
    env = _env(tmp_path, monkeypatch)
    endpoint_id = _endpoint(env, tmp_path / "media")

    result = _invoke(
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
            "--schedule-enabled",
            "--schedule-mode",
            "cron",
            "--cron",
            "*/5 * * * *",
        ],
        env,
    )

    assert result.exit_code == 0, result.output
    assert _json_line(result.stdout)["schedule"]["cron"] == "*/5 * * * *"


def test_cli_library_add_invalid_schedule_fails(tmp_path: Path, monkeypatch) -> None:
    env = _env(tmp_path, monkeypatch)
    endpoint_id = _endpoint(env, tmp_path / "media")

    result = _invoke(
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
            "--schedule-enabled",
            "--schedule-mode",
            "cron",
        ],
        env,
    )

    assert result.exit_code == 1
    assert "cron" in result.output.lower()
