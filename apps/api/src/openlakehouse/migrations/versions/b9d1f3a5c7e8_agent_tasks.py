"""questions the workspace agent answers on a schedule (ADR-0069)

Revision ID: b9d1f3a5c7e8
Revises: a7c9e1b3d5f7
Create Date: 2026-12-22 17:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b9d1f3a5c7e8"
down_revision = "a7c9e1b3d5f7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_tasks",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(32), nullable=False),
        sa.Column("question", sa.String(2000), nullable=False),
        sa.Column("cron", sa.String(128), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("conversation_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_tasks_owner_id", "agent_tasks", ["owner_id"])
    op.create_index("ix_agent_tasks_next_run_at", "agent_tasks", ["next_run_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_tasks_next_run_at", "agent_tasks")
    op.drop_index("ix_agent_tasks_owner_id", "agent_tasks")
    op.drop_table("agent_tasks")
