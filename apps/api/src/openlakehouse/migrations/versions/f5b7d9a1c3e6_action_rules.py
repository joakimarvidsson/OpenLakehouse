"""always-allow rules for app requests (ADR-0056)

Revision ID: f5b7d9a1c3e6
Revises: e3a5c7e9b1d4
Create Date: 2026-12-18 22:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f5b7d9a1c3e6"
down_revision = "e3a5c7e9b1d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("action_requests", sa.Column("grant_id", sa.String(32), nullable=True))
    op.create_table(
        "action_rules",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(32), nullable=False),
        sa.Column("grant_id", sa.String(32), nullable=False),
        sa.Column("client", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("match", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("window_uses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("uses", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_action_rules_user_id", "action_rules", ["user_id"])
    op.create_index("ix_action_rules_grant_id", "action_rules", ["grant_id"])


def downgrade() -> None:
    op.drop_index("ix_action_rules_grant_id", "action_rules")
    op.drop_index("ix_action_rules_user_id", "action_rules")
    op.drop_table("action_rules")
    op.drop_column("action_requests", "grant_id")
