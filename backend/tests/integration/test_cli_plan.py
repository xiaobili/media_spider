import json
from pathlib import Path

from app.cli import app
from typer.testing import CliRunner


def _invoke(args: list[str], env: dict[str, str]) -> object:
    return CliRunner().invoke(app, args, env=env)


def _json_line(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def _prepare_environment(tmp_path: Path, monkeypatch) -> dict[str, str]:
    data_dir = tmp_path / "data"
    media = tmp_path / "media"
    (media / "Movies" / "泥面人").mkdir(parents=True)
    (media / "Movies" / "泥面人" / "1080p.mkv").write_bytes(b"video")
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-plan-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    return {"env": env, "media": str(media), "data_dir": str(data_dir)}


def test_cli_scan_then_plan(tmp_path: Path, monkeypatch) -> None:
    setup = _prepare_environment(tmp_path, monkeypatch)
    env = setup["env"]

    endpoint = _invoke(
        ["endpoint-add", "--name", "local", "--base-url", setup["media"]], env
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
        ],
        env,
    )
    assert library.exit_code == 0, library.output
    library_id = _json_line(library.stdout)["id"]

    scan = _invoke(["run", "--library", library_id], env)
    assert scan.exit_code == 0, scan.output

    planned = _invoke(["plan", "--library", library_id], env)

    assert planned.exit_code == 0, planned.output
    payload = _json_line(planned.stdout)
    assert payload["status"] == "planned"
    assert payload["stats"]["ops"] == 1
    assert payload["stats"]["selected"] == 1
    assert payload["operations"][0]["kind"] == "rename"
    assert payload["operations"][0]["source_path"] == "/泥面人/1080p.mkv"
    assert payload["operations"][0]["target_path"] == "/泥面人/泥面人.mkv"


def test_cli_plan_unknown_library_fails(tmp_path: Path, monkeypatch) -> None:
    env = {
        "MEDIASPIDER_DATA_DIR": str(tmp_path / "data"),
        "MEDIASPIDER_SECRET_KEY": "cli-plan-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(["plan", "--library", "lib_missing"], env)

    assert result.exit_code == 1
    assert "NOT_FOUND" in result.output
