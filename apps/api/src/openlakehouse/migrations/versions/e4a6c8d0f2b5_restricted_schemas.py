"""schemas that only engineers and admins can read (ADR-0086)

Revision ID: e4a6c8d0f2b5
Revises: d3f5b7c9e1a4
Create Date: 2026-12-25 20:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e4a6c8d0f2b5"
down_revision = "d3f5b7c9e1a4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "restricted_schemas",
        sa.Column("name", sa.String(63), primary_key=True),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("restricted_schemas")
