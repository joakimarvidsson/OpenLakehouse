"""notes users save for the workspace agent (ADR-0057)

Revision ID: a7c9e1b3d5f7
Revises: f5b7d9a1c3e6
Create Date: 2026-12-18 23:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1b3d5f7"
down_revision = "f5b7d9a1c3e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_memories",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(32), nullable=False),
        sa.Column("note", sa.String(300), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_memories_user_id", "agent_memories", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_agent_memories_user_id", "agent_memories")
    op.drop_table("agent_memories")
