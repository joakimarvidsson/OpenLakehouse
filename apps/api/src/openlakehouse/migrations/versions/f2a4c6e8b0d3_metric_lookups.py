"""metrics split by columns of other tables (ADR-0103)

Revision ID: f2a4c6e8b0d3
Revises: c1e3a5b7d9f2
Create Date: 2026-12-26 05:50:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f2a4c6e8b0d3"
down_revision = "c1e3a5b7d9f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_defs", sa.Column("lookups", sa.JSON(), nullable=False, server_default="[]"))


def downgrade() -> None:
    op.drop_column("metric_defs", "lookups")
