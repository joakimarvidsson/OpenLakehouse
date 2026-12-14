"""feature views (ADR-0033)

Revision ID: e1b3d5f7a9c2
Revises: d8f0a2c4e6b3
Create Date: 2026-12-14 03:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e1b3d5f7a9c2"
down_revision = "d8f0a2c4e6b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feature_views",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(48), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("source_table", sa.String(256), nullable=False),
        sa.Column("entity_column", sa.String(128), nullable=False),
        sa.Column("time_column", sa.String(128), nullable=False),
        sa.Column("features", sa.JSON(), nullable=False),
        sa.Column("availability_lag_s", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("ttl_s", sa.Integer(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_feature_views_name", "feature_views", ["name"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_feature_views_name", table_name="feature_views")
    op.drop_table("feature_views")
