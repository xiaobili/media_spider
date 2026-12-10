"""Per-library schedule column (M6).

Revision ID: 0002_library_schedule
Revises: 0001_initial
Create Date: 2026-12-10
"""

import sqlalchemy as sa
from alembic import op

revision: str = "0002_library_schedule"
down_revision: str | None = "0001_initial"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("libraries")}
    if "schedule_json" not in columns:
        op.add_column(
            "libraries",
            sa.Column(
                "schedule_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("libraries")}
    if "schedule_json" in columns:
        op.drop_column("libraries", "schedule_json")
