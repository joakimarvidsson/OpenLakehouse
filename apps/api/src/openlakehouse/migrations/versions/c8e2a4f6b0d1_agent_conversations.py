"""saved workspace-agent conversations (ADR-0047)

Revision ID: c8e2a4f6b0d1
Revises: b5d7f9a1c3e6
Create Date: 2026-12-18 12:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c8e2a4f6b0d1"
down_revision = "b5d7f9a1c3e6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_conversations",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(32), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("messages", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_agent_conversations_owner_id", "agent_conversations", ["owner_id"])
    op.create_index("ix_agent_conversations_updated_at", "agent_conversations", ["updated_at"])


def downgrade() -> None:
    op.drop_index("ix_agent_conversations_updated_at", "agent_conversations")
    op.drop_index("ix_agent_conversations_owner_id", "agent_conversations")
    op.drop_table("agent_conversations")
