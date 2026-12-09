"""Initial schema.

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-09
"""

from alembic import op
from app.db import models  # noqa: F401  (register metadata)
from app.db.base import Base

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    Base.metadata.create_all(bind=op.get_bind())


def downgrade() -> None:
    Base.metadata.drop_all(bind=op.get_bind())
