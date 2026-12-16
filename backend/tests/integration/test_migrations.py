from pathlib import Path

from alembic import command
from app.db.migrate import downgrade_to_base, make_config, upgrade_to_head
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
    "target_artifacts",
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


def test_0005_clears_legacy_changesets_and_creates_artifacts(tmp_path: Path) -> None:
    url = _sync_url(tmp_path)
    command.upgrade(make_config(url), "0004_change_op_history_index")

    engine = create_engine(url)
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO change_sets "
                "(id, library_id, status, policy, stats_json, created_at) "
                "VALUES ('cs_legacy', 'lib_legacy', 'applied', 'review_all', '{}', "
                "'2026-12-01T00:00:00Z')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO change_ops "
                "(id, changeset_id, kind, payload_json, status, created_at, updated_at) "
                "VALUES ('op_legacy', 'cs_legacy', 'mkdir', '{}', 'applied', "
                "'2026-12-01T00:00:00Z', '2026-12-01T00:00:00Z')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO backups "
                "(id, op_id, original_path, backup_path, created_at) "
                "VALUES ('bak_legacy', 'op_legacy', '/a', '/b', "
                "'2026-12-01T00:00:00Z')"
            )
        )

    upgrade_to_head(url)

    with engine.begin() as connection:
        tables = set(inspect(connection).get_table_names())
        assert "target_artifacts" in tables
        columns = {
            column["name"]
            for column in inspect(connection).get_columns("change_ops")
        }
        assert "content_sha256" in columns
        for table in ("change_ops", "change_sets", "backups"):
            count = connection.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
            assert count == 0
        connection.execute(
            text(
                "INSERT INTO change_sets "
                "(id, library_id, status, policy, stats_json, created_at) "
                "VALUES ('cs_new', 'lib_new', 'partially_applied', 'review_all', '{}', "
                "'2026-12-16T00:00:00Z')"
            )
        )
        connection.execute(
            text(
                "INSERT INTO change_ops "
                "(id, changeset_id, kind, status, payload_json, created_at, updated_at) "
                "VALUES ('op_undone', 'cs_new', 'mkdir', 'undone', '{}', "
                "'2026-12-16T00:00:00Z', '2026-12-16T00:00:00Z')"
            )
        )
    engine.dispose()
