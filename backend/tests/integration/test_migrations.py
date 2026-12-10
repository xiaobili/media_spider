from pathlib import Path

from app.db.migrate import downgrade_to_base, upgrade_to_head
from sqlalchemy import create_engine, inspect, text

EXPECTED_TABLES = {
    "users",
    "sessions",
    "endpoints",
    "naming_templates",
    "libraries",
    "provider_configs",
    "provider_cache",
    "media_items",
    "media_files",
    "candidates",
    "runs",
    "run_logs",
    "change_sets",
    "change_ops",
    "overrides",
    "settings",
    "backups",
}


def _sync_url(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'migration.db'}"


def test_upgrade_creates_all_tables_and_records_head(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)

    upgrade_to_head(url)

    engine = create_engine(url)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
        version = connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    engine.dispose()

    assert tables == EXPECTED_TABLES | {"alembic_version"}
    assert version is not None


def test_upgrade_is_idempotent(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)

    upgrade_to_head(url)
    upgrade_to_head(url)

    engine = create_engine(url)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
    engine.dispose()

    assert tables == EXPECTED_TABLES | {"alembic_version"}


def test_downgrade_removes_application_tables(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)
    upgrade_to_head(url)

    downgrade_to_base(url)

    engine = create_engine(url)
    with engine.connect() as connection:
        tables = set(inspect(connection).get_table_names())
    engine.dispose()

    assert tables == {"alembic_version"}


def test_upgrade_adds_schedule_json_to_existing_libraries_table(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)
    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text("CREATE TABLE libraries (id TEXT PRIMARY KEY, name TEXT NOT NULL)")
        )
    engine.dispose()

    upgrade_to_head(url)

    engine = create_engine(url)
    with engine.connect() as connection:
        columns = {
            column["name"] for column in inspect(connection).get_columns("libraries")
        }
    engine.dispose()
    assert "schedule_json" in columns


def test_upgrade_adds_status_before_ignore_to_media_items(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)

    upgrade_to_head(url)

    engine = create_engine(url)
    with engine.connect() as connection:
        columns = {
            column["name"] for column in inspect(connection).get_columns("media_items")
        }
    engine.dispose()
    assert "status_before_ignore" in columns
