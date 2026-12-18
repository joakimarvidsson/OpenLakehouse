"""approval requests from MCP write tools (ADR-0052)

Revision ID: e3a5c7e9b1d4
Revises: d1f3a5c7e9b2
Create Date: 2026-12-18 18:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e3a5c7e9b1d4"
down_revision = "d1f3a5c7e9b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "action_requests",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("requester_id", sa.String(32), nullable=False),
        sa.Column("requester", sa.String(64), nullable=False),
        sa.Column("client", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(1000), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
    )
    op.create_index("ix_action_requests_requester_id", "action_requests", ["requester_id"])
    op.create_index("ix_action_requests_status", "action_requests", ["status"])


def downgrade() -> None:
    op.drop_index("ix_action_requests_status", "action_requests")
    op.drop_index("ix_action_requests_requester_id", "action_requests")
    op.drop_table("action_requests")
