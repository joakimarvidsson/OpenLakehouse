"""file-arrival triggers on schedules (ADR-0031)

Revision ID: c6e8f0a2b4d1
Revises: b4d6f8a0c2e1
Create Date: 2026-12-14 01:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c6e8f0a2b4d1"
down_revision = "b4d6f8a0c2e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_schedules", sa.Column("watch_path", sa.String(256), nullable=True))


def downgrade() -> None:
    op.drop_column("pipeline_schedules", "watch_path")
