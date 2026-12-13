"""incremental SQL models: materialization and unique_key (ADR-0026)

Revision ID: a9c3e5f7b2d4
Revises: f2b8d4c6a1e7
Create Date: 2026-12-13 23:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a9c3e5f7b2d4"
down_revision = "f2b8d4c6a1e7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sql_models", sa.Column("materialization", sa.String(16), nullable=False, server_default="table"))
    op.add_column("sql_models", sa.Column("unique_key", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("sql_models", "unique_key")
    op.drop_column("sql_models", "materialization")
