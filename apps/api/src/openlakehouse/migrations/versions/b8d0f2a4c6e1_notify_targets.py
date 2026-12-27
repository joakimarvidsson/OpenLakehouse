"""destinations outside the platform for failed runs and alerts (ADR-0202)

Revision ID: b8d0f2a4c6e1
Revises: a7c9e1b3d5f2
Create Date: 2026-12-27 15:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b8d0f2a4c6e1"
down_revision = "a7c9e1b3d5f2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_alerts", sa.Column("tell", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table(
        "notify_targets",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False, unique=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("address_encrypted", sa.Text(), nullable=False),
        sa.Column("shown", sa.String(300), nullable=False),
        sa.Column("origin", sa.String(300), nullable=False),
        sa.Column("events", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "notify_messages",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("target_id", sa.String(32), nullable=False),
        sa.Column("key", sa.String(128), nullable=False),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("path", sa.String(300), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("next_try_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("target_id", "key", name="uq_notify_messages_target_key"),
    )
    op.create_index("ix_notify_messages_next_try_at", "notify_messages", ["next_try_at"])
    op.create_index("ix_notify_messages_created_at", "notify_messages", ["created_at"])


def downgrade() -> None:
    op.drop_table("notify_messages")
    op.drop_table("notify_targets")
    op.drop_column("metric_alerts", "tell")
