"""Application configuration loaded from environment variables."""

from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARN", "ERROR"]


class Settings(BaseSettings):
    """Runtime settings.

    Read order per design: environment variables > ``settings.json`` (non-secret,
    merged later by the settings service) > defaults. Secrets never come from the
    database.
    """

    model_config = SettingsConfigDict(
        env_prefix="MEDIASPIDER_",
        case_sensitive=False,
        extra="ignore",
        env_file=".env",
    )

    host: str = "0.0.0.0"
    port: int = Field(default=8080, ge=1, le=65535)
    data_dir: Path = Path("/data")
    secret_key: SecretStr | None = None
    log_level: LogLevel = "INFO"
    tz: str = "Asia/Shanghai"
    admin_user: str = "admin"
    admin_password: SecretStr | None = None
    max_concurrent_runs: int = Field(default=1, ge=1)
    provider_concurrency: int = Field(default=4, ge=1)
    db_busy_timeout_ms: int = Field(default=5000, ge=0)
    session_days: int = Field(default=7, ge=1)
    static_dir: Path = Path("/app/static")
    public_base_url: str | None = None
    scheduler_enabled: bool = True

    @field_validator("log_level", mode="before")
    @classmethod
    def _normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator("public_base_url")
    @classmethod
    def _normalize_public_base_url(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not value.startswith(("http://", "https://")):
            raise ValueError("public_base_url must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("tz")
    @classmethod
    def _validate_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown timezone: {value}") from exc
        return value

    @property
    def db_path(self) -> Path:
        return self.data_dir / "mediaspider.db"

    @property
    def database_url(self) -> str:
        return f"sqlite+aiosqlite:///{self.db_path}"

    @property
    def backups_db_dir(self) -> Path:
        return self.data_dir / "backups" / "db"

    @property
    def backups_files_dir(self) -> Path:
        return self.data_dir / "backups" / "files"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def secret_key_value(self) -> str | None:
        return self.secret_key.get_secret_value() if self.secret_key is not None else None

    @property
    def admin_password_value(self) -> str | None:
        return (
            self.admin_password.get_secret_value() if self.admin_password is not None else None
        )
