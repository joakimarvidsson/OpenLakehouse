"""table-change triggers on schedules (ADR-0027)

Revision ID: b4d6f8a0c2e1
Revises: a9c3e5f7b2d4
Create Date: 2026-12-13 23:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b4d6f8a0c2e1"
down_revision = "a9c3e5f7b2d4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_schedules", sa.Column("trigger_type", sa.String(16), nullable=False, server_default="cron"))
    op.add_column("pipeline_schedules", sa.Column("watch_tables", sa.JSON(), nullable=True))
    op.add_column("pipeline_schedules", sa.Column("watch_state", sa.JSON(), nullable=True))
    op.add_column("pipeline_schedules", sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    for col in ("last_checked_at", "watch_state", "watch_tables", "trigger_type"):
        op.drop_column("pipeline_schedules", col)
