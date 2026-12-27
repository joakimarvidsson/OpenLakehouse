"""vectors of table descriptions survive a restart (ADR-0218)

Revision ID: d4f6a8c0e2b1
Revises: c1e3a5f7b9d2
Create Date: 2026-12-27 20:15:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d4f6a8c0e2b1"
down_revision = "c1e3a5f7b9d2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "text_vectors",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("vector", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_text_vectors_created_at", "text_vectors", ["created_at"])


def downgrade() -> None:
    op.drop_table("text_vectors")
