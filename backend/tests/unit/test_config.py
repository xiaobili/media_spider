from pathlib import Path

import pytest
from app.core.config import Settings
from pydantic import ValidationError as PydanticValidationError


def test_defaults_match_design(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)

    assert settings.host == "0.0.0.0"
    assert settings.port == 8080
    assert settings.data_dir == tmp_path
    assert settings.log_level == "INFO"
    assert settings.tz == "Asia/Shanghai"
    assert settings.admin_user == "admin"
    assert settings.admin_password is None
    assert settings.max_concurrent_runs == 1
    assert settings.provider_concurrency == 4
    assert settings.db_busy_timeout_ms == 5000
    assert settings.session_days == 7
    assert settings.static_dir == Path("/app/static")


def test_derived_paths(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)

    assert settings.db_path == tmp_path / "mediaspider.db"
    assert settings.database_url == f"sqlite+aiosqlite:///{tmp_path / 'mediaspider.db'}"
    assert settings.backups_db_dir == tmp_path / "backups" / "db"
    assert settings.backups_files_dir == tmp_path / "backups" / "files"
    assert settings.logs_dir == tmp_path / "logs"


def test_environment_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MEDIASPIDER_HOST", "127.0.0.1")
    monkeypatch.setenv("MEDIASPIDER_PORT", "9090")
    monkeypatch.setenv("MEDIASPIDER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MEDIASPIDER_LOG_LEVEL", "debug")
    monkeypatch.setenv("MEDIASPIDER_ADMIN_PASSWORD", "s3cret")

    settings = Settings()

    assert settings.host == "127.0.0.1"
    assert settings.port == 9090
    assert settings.data_dir == tmp_path
    assert settings.log_level == "DEBUG"
    assert settings.admin_password is not None
    assert settings.admin_password.get_secret_value() == "s3cret"


@pytest.mark.parametrize(
    ("env_key", "value"),
    [
        ("MEDIASPIDER_PORT", "0"),
        ("MEDIASPIDER_PORT", "70000"),
        ("MEDIASPIDER_LOG_LEVEL", "verbose"),
        ("MEDIASPIDER_TZ", "Nowhere/Invalid"),
        ("MEDIASPIDER_SESSION_DAYS", "0"),
        ("MEDIASPIDER_PROVIDER_CONCURRENCY", "0"),
    ],
)
def test_invalid_values_are_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env_key: str, value: str
) -> None:
    monkeypatch.setenv("MEDIASPIDER_DATA_DIR", str(tmp_path))
    monkeypatch.setenv(env_key, value)

    with pytest.raises(PydanticValidationError):
        Settings()
