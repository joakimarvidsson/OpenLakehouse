"""answers to scheduled questions can be told outside the platform (ADR-0202)

Revision ID: c1e3a5f7b9d2
Revises: b8d0f2a4c6e1
Create Date: 2026-12-27 15:30:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c1e3a5f7b9d2"
down_revision = "b8d0f2a4c6e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_tasks", sa.Column("tell", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("agent_tasks", "tell")
