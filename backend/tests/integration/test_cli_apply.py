import json
from pathlib import Path

from app.cli import app
from typer.testing import CliRunner


def _invoke(args: list[str], env: dict[str, str]) -> object:
    return CliRunner().invoke(app, args, env=env)


def _json_line(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def test_cli_apply_then_undo(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    media = tmp_path / "media"
    (media / "Movies" / "泥面人").mkdir(parents=True)
    source = media / "Movies" / "泥面人" / "1080p.mkv"
    source.write_bytes(b"video")
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-apply-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    endpoint = _invoke(
        ["endpoint-add", "--name", "local", "--base-url", str(media)], env
    )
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
        ],
        env,
    )
    library_id = _json_line(library.stdout)["id"]
    assert _invoke(["run", "--library", library_id], env).exit_code == 0

    planned = _invoke(["plan", "--library", library_id], env)
    assert planned.exit_code == 0, planned.output
    changeset_id = _json_line(planned.stdout)["id"]

    applied = _invoke(["apply", "--changeset", changeset_id], env)

    assert applied.exit_code == 0, applied.output
    applied_payload = _json_line(applied.stdout)
    assert applied_payload["status"] == "applied"
    assert (media / "Movies" / "泥面人" / "泥面人.mkv").exists()
    assert not source.exists()

    undone = _invoke(["undo", "--changeset", changeset_id], env)

    assert undone.exit_code == 0, undone.output
    undone_payload = _json_line(undone.stdout)
    assert undone_payload["status"] == "undone"
    assert source.exists()
    assert not (media / "Movies" / "泥面人" / "泥面人.mkv").exists()


def test_cli_apply_unknown_changeset_fails(tmp_path: Path, monkeypatch) -> None:
    env = {
        "MEDIASPIDER_DATA_DIR": str(tmp_path / "data"),
        "MEDIASPIDER_SECRET_KEY": "cli-apply-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(["apply", "--changeset", "cs_missing"], env)

    assert result.exit_code == 1
    assert "NOT_FOUND" in result.output
