"""the question that a saved query answers, confirmed by an engineer (ADR-0113)

Revision ID: e4a6c8d0f2b3
Revises: d3f5b7c9e1a2
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "e4a6c8d0f2b3"
down_revision = "d3f5b7c9e1a2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("saved_queries", sa.Column("question", sa.Text(), nullable=True))
    op.add_column("saved_queries", sa.Column("checked_by", sa.String(64), nullable=True))
    op.add_column("saved_queries", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("saved_queries", "checked_at")
    op.drop_column("saved_queries", "checked_by")
    op.drop_column("saved_queries", "question")
