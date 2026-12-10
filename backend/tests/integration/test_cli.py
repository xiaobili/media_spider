import json
import sqlite3
from pathlib import Path

from app.cli import app
from typer.testing import CliRunner


def _invoke(args: list[str], env: dict[str, str]) -> object:
    return CliRunner().invoke(app, args, env=env)


def _json_line(output: str) -> dict:
    return json.loads(output.strip().splitlines()[-1])


def test_cli_configures_and_runs_identification(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    media = tmp_path / "media"
    (media / "TV" / "Show").mkdir(parents=True)
    (media / "TV" / "Show" / "e01.mkv").write_bytes(b"video")
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    endpoint = _invoke(
        ["endpoint-add", "--name", "local", "--base-url", str(media)], env
    )
    assert endpoint.exit_code == 0, endpoint.output
    endpoint_id = _json_line(endpoint.stdout)["id"]

    library = _invoke(
        [
            "library-add",
            "--name",
            "TV",
            "--endpoint",
            endpoint_id,
            "--root-path",
            "/TV",
            "--media-type",
            "tv",
        ],
        env,
    )
    assert library.exit_code == 0, library.output
    library_id = _json_line(library.stdout)["id"]

    result = _invoke(["run", "--library", library_id], env)

    assert result.exit_code == 0, result.output
    payload = _json_line(result.stdout)
    assert payload["status"] == "completed"
    assert payload["stage"] == "done"
    assert payload["stats"]["scanned"] == 1
    assert payload["stats"]["processed"] == 1
    assert payload["stats"]["needs_review"] == 1

    connection = sqlite3.connect(data_dir / "mediaspider.db")
    try:
        items = connection.execute(
            "SELECT kind, status FROM media_items ORDER BY kind"
        ).fetchall()
        runs = connection.execute("SELECT status FROM runs").fetchall()
    finally:
        connection.close()
    assert ("tv", "needs_review") in items
    assert ("episode", "parsed") in items
    assert runs == [("completed",)]


def test_cli_provider_set_encrypts_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(
        ["provider-set", "--provider", "tmdb", "--api-key", "super-secret"], env
    )

    assert result.exit_code == 0, result.output
    connection = sqlite3.connect(data_dir / "mediaspider.db")
    try:
        stored = connection.execute(
            "SELECT credentials_enc FROM provider_configs WHERE provider = 'tmdb'"
        ).fetchone()
    finally:
        connection.close()
    assert stored is not None
    assert "super-secret" not in stored[0]


def test_cli_run_unknown_library_fails(tmp_path: Path, monkeypatch) -> None:
    env = {
        "MEDIASPIDER_DATA_DIR": str(tmp_path / "data"),
        "MEDIASPIDER_SECRET_KEY": "cli-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(["run", "--library", "lib_missing"], env)

    assert result.exit_code == 1
    assert "NOT_FOUND" in result.output


def test_cli_openlist_endpoint_stores_credentials(
    tmp_path: Path, monkeypatch
) -> None:
    data_dir = tmp_path / "data"
    env = {
        "MEDIASPIDER_DATA_DIR": str(data_dir),
        "MEDIASPIDER_SECRET_KEY": "cli-openlist-secret",
        "MEDIASPIDER_LOG_LEVEL": "ERROR",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    result = _invoke(
        [
            "endpoint-add",
            "--name",
            "openlist",
            "--base-url",
            "http://openlist.local",
            "--kind",
            "openlist",
            "--token",
            "openlist-token",
        ],
        env,
    )

    assert result.exit_code == 0, result.output
    connection = sqlite3.connect(data_dir / "mediaspider.db")
    try:
        stored = connection.execute(
            "SELECT credentials_enc FROM endpoints WHERE name = 'openlist'"
        ).fetchone()
    finally:
        connection.close()
    assert stored is not None and "openlist-token" not in stored[0]
    from app.core.crypto import SecretCipher

    credentials = json.loads(SecretCipher("cli-openlist-secret").decrypt(stored[0]))
    assert credentials["token"] == "openlist-token"
