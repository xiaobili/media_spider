"""Index applied change history used by preflight skip checks.

Revision ID: 0004_change_op_history_index
Revises: 0003_item_ignore_state
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0004_change_op_history_index"
down_revision: str | None = "0003_item_ignore_state"
branch_labels: str | None = None
depends_on: str | None = None

INDEX_NAME = "idx_ops_kind_status_applied"


def upgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("change_ops")}
    if INDEX_NAME not in indexes:
        op.create_index(INDEX_NAME, "change_ops", ["kind", "status", "applied_at"])


def downgrade() -> None:
    bind = op.get_bind()
    indexes = {index["name"] for index in sa.inspect(bind).get_indexes("change_ops")}
    if INDEX_NAME in indexes:
        op.drop_index(INDEX_NAME, table_name="change_ops")
