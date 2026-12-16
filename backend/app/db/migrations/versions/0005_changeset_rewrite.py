"""Target artifact ledger, op content hash and legacy changeset cleanup.

Revision ID: 0005_changeset_rewrite
Revises: 0004_change_op_history_index
Create Date: 2026-12-16
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0005_changeset_rewrite"
down_revision: str | None = "0004_change_op_history_index"
branch_labels: str | None = None
depends_on: str | None = None

STATUS_CHECK_NAME = "ck_change_ops_status"
OLD_STATUSES = "'pending','running','applied','failed','skipped'"
NEW_STATUSES = f"{OLD_STATUSES},'undone'"
ARTIFACTS_INDEX = "idx_artifacts_endpoint_root"


def _status_check_definition(bind: sa.engine.Connection) -> str | None:
    constraints = sa.inspect(bind).get_check_constraints("change_ops")
    for constraint in constraints:
        if constraint.get("name") == STATUS_CHECK_NAME:
            return str(constraint.get("sqltext", ""))
    return None


def _rebuild_status_check(bind: sa.engine.Connection, statuses: str) -> None:
    definition = _status_check_definition(bind)
    if definition is None:
        with op.batch_alter_table("change_ops", recreate="always") as batch_op:
            batch_op.create_check_constraint(
                STATUS_CHECK_NAME, f"status IN ({statuses})"
            )
        return
    with op.batch_alter_table("change_ops", recreate="always") as batch_op:
        batch_op.drop_constraint(STATUS_CHECK_NAME, type_="check")
        batch_op.create_check_constraint(STATUS_CHECK_NAME, f"status IN ({statuses})")


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "target_artifacts" not in tables:
        op.create_table(
            "target_artifacts",
            sa.Column("endpoint_id", sa.Text(), nullable=False),
            sa.Column("target_root", sa.Text(), nullable=False),
            sa.Column("path", sa.Text(), nullable=False),
            sa.Column("content_sha256", sa.Text(), nullable=False),
            sa.Column("source_url", sa.Text(), nullable=True),
            sa.Column("size", sa.Integer(), nullable=True),
            sa.Column("mtime_ms", sa.Integer(), nullable=True),
            sa.Column("last_op_id", sa.Text(), nullable=True),
            sa.Column("last_changeset_id", sa.Text(), nullable=True),
            sa.Column("updated_at", sa.Text(), nullable=False),
            sa.PrimaryKeyConstraint(
                "endpoint_id", "target_root", "path", name="pk_target_artifacts"
            ),
        )
    artifact_indexes = {
        index["name"] for index in sa.inspect(bind).get_indexes("target_artifacts")
    }
    if ARTIFACTS_INDEX not in artifact_indexes:
        op.create_index(
            ARTIFACTS_INDEX, "target_artifacts", ["endpoint_id", "target_root"]
        )

    columns = {column["name"] for column in sa.inspect(bind).get_columns("change_ops")}
    if "content_sha256" not in columns:
        op.add_column(
            "change_ops", sa.Column("content_sha256", sa.Text(), nullable=True)
        )

    definition = _status_check_definition(bind)
    if definition is None or "'undone'" not in definition:
        _rebuild_status_check(bind, NEW_STATUSES)

    for table in ("change_ops", "change_sets", "backups"):
        op.execute(sa.text(f"DELETE FROM {table}"))


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())
    if "target_artifacts" in tables:
        op.drop_table("target_artifacts")

    if "change_ops" in tables:
        definition = _status_check_definition(bind)
        if definition is not None and "'undone'" in definition:
            _rebuild_status_check(bind, OLD_STATUSES)
        columns = {
            column["name"]
            for column in sa.inspect(bind).get_columns("change_ops")
        }
        if "content_sha256" in columns:
            op.drop_column("change_ops", "content_sha256")
