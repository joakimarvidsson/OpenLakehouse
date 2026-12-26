"""What made the difference, on a metric alert that reached its limit (ADR-0105)

Revision ID: a7c9e1b3d5f8
Revises: f2a4c6e8b0d3
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1b3d5f8"
down_revision = "f2a4c6e8b0d3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_alerts", sa.Column("why", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("metric_alerts", "why")
