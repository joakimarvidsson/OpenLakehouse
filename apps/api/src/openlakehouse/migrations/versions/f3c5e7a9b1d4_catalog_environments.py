"""catalog environments on runs, schedules and backfills (ADR-0034)

Revision ID: f3c5e7a9b1d4
Revises: e1b3d5f7a9c2
Create Date: 2026-12-14 04:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f3c5e7a9b1d4"
down_revision = "e1b3d5f7a9c2"
branch_labels = None
depends_on = None

TABLES = ("pipeline_runs", "pipeline_schedules", "pipeline_backfills")


def upgrade() -> None:
    for t in TABLES:
        op.add_column(t, sa.Column("environment", sa.String(16), nullable=False, server_default="prod"))


def downgrade() -> None:
    for t in TABLES:
        op.drop_column(t, "environment")
