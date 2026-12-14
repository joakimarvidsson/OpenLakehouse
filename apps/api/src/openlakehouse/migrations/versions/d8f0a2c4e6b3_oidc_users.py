"""single sign-on users (ADR-0032)

Revision ID: d8f0a2c4e6b3
Revises: c6e8f0a2b4d1
Create Date: 2026-12-14 02:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d8f0a2c4e6b3"
down_revision = "c6e8f0a2b4d1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("auth_source", sa.String(16), nullable=False, server_default="local"))
    op.add_column("users", sa.Column("external_id", sa.String(256), nullable=True))
    op.create_index("ix_users_external_id", "users", ["external_id"], unique=True)
    op.add_column("users", sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "last_login_at")
    op.drop_index("ix_users_external_id", table_name="users")
    op.drop_column("users", "external_id")
    op.drop_column("users", "auth_source")
