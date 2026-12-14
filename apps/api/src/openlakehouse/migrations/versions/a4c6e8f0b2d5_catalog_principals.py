"""per-user Polaris catalog principals (ADR-0035)

Revision ID: a4c6e8f0b2d5
Revises: f3c5e7a9b1d4
Create Date: 2026-12-14 05:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a4c6e8f0b2d5"
down_revision = "f3c5e7a9b1d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "catalog_principals",
        sa.Column("owner_id", sa.String(32), primary_key=True),
        sa.Column("owner_name", sa.String(128), nullable=False),
        sa.Column("principal", sa.String(64), nullable=False, unique=True),
        sa.Column("client_id", sa.String(128), nullable=False),
        sa.Column("secret_encrypted", sa.Text(), nullable=False),
        sa.Column("roles", sa.String(128), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("catalog_principals")
