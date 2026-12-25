"""earlier versions of SQL models and dashboards (ADR-0084)

Revision ID: d3f5b7c9e1a4
Revises: c1e3f5a7b9d2
Create Date: 2026-12-25 17:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d3f5b7c9e1a4"
down_revision = "c1e3f5a7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "asset_versions",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("asset", sa.String(128), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("written_by", sa.String(64), nullable=False),
        sa.Column("written_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("changed_by", sa.String(64), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_asset_versions_asset", "asset_versions", ["kind", "asset", "changed_at"])


def downgrade() -> None:
    op.drop_index("ix_asset_versions_asset", "asset_versions")
    op.drop_table("asset_versions")
