"""why a run failed, found out by the assistant (ADR-0071)

Revision ID: c1e3f5a7b9d2
Revises: b9d1f3a5c7e8
Create Date: 2026-12-22 18:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c1e3f5a7b9d2"
down_revision = "b9d1f3a5c7e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "run_explanations",
        sa.Column("run_id", sa.String(32), sa.ForeignKey("pipeline_runs.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("text", sa.Text(), nullable=True),
        sa.Column("model", sa.String(200), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("same_as", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_run_explanations_created_at", "run_explanations", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_run_explanations_created_at", "run_explanations")
    op.drop_table("run_explanations")
