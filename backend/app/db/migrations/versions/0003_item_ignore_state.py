"""Persist the status before an item was ignored.

Revision ID: 0003_item_ignore_state
Revises: 0002_library_schedule
Create Date: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0003_item_ignore_state"
down_revision: str | None = "0002_library_schedule"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("media_items")}
    if "status_before_ignore" not in columns:
        op.add_column(
            "media_items",
            sa.Column("status_before_ignore", sa.Text(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("media_items")}
    if "status_before_ignore" in columns:
        op.drop_column("media_items", "status_before_ignore")
