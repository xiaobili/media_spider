"""Programmatic Alembic entry points used by startup and tests."""

from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text

BACKEND_ROOT = Path(__file__).resolve().parents[2]
MIGRATIONS_DIR = BACKEND_ROOT / "app" / "db" / "migrations"


def _sync_url(database_url: str) -> str:
    return database_url.replace("sqlite+aiosqlite://", "sqlite://", 1)


def make_config(database_url: str) -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", _sync_url(database_url))
    return config


def upgrade_to_head(database_url: str) -> None:
    command.upgrade(make_config(database_url), "head")


def downgrade_to_base(database_url: str) -> None:
    command.downgrade(make_config(database_url), "base")


def head_revision() -> str | None:
    directory = ScriptDirectory.from_config(make_config("sqlite://"))
    return directory.get_current_head()


def current_revision(database_url: str) -> str | None:
    engine = create_engine(_sync_url(database_url))
    try:
        with engine.connect() as connection:
            value = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
            return str(value) if value is not None else None
    except Exception:
        return None
    finally:
        engine.dispose()
