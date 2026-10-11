"""connections: registry of external sources for ingestion connectors

Revision ID: b7d2f4a61c03
Revises: a1c3e5f70902
Create Date: 2026-10-11 18:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b7d2f4a61c03"
down_revision = "a1c3e5f70902"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "connections",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("config", sa.JSON(), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_connections_name", "connections", ["name"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_connections_name", "connections")
    op.drop_table("connections")
