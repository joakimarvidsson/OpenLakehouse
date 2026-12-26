"""metrics that are defined once (ADR-0096)

Revision ID: b7d9f1a3c5e8
Revises: e4a6c8d0f2b5
Create Date: 2026-12-26 02:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b7d9f1a3c5e8"
down_revision = "e4a6c8d0f2b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "metric_defs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(63), nullable=False, unique=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("table_name", sa.String(130), nullable=False),
        sa.Column("expression", sa.Text(), nullable=False),
        sa.Column("filter", sa.Text(), nullable=False),
        sa.Column("time_column", sa.String(255), nullable=True),
        sa.Column("dimensions", sa.JSON(), nullable=False),
        sa.Column("unit", sa.String(32), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("dashboard_widgets", sa.Column("metric", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM dashboard_widgets WHERE metric IS NOT NULL")  # they have no SQL of their own
    op.drop_column("dashboard_widgets", "metric")
    op.drop_table("metric_defs")
