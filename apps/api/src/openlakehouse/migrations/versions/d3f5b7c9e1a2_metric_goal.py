"""a goal for each period on a metric (ADR-0111)

Revision ID: d3f5b7c9e1a2
Revises: c1e3a5b7d9f0
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "d3f5b7c9e1a2"
down_revision = "c1e3a5b7d9f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_defs", sa.Column("goal", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("metric_defs", "goal")
