"""SCIM provisioning and single logout (ADR-0039)

Revision ID: b5d7f9a1c3e6
Revises: a4c6e8f0b2d5
Create Date: 2026-12-14 22:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "b5d7f9a1c3e6"
down_revision = "a4c6e8f0b2d5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("scim_external_id", sa.String(256), nullable=True))
    op.add_column("users", sa.Column("scim_active", sa.Boolean(), nullable=True))
    op.add_column("users", sa.Column("session_epoch", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("sessions_revoked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_users_scim_external_id", "users", ["scim_external_id"])
    op.create_table(
        "scim_groups",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("display_name", sa.String(256), nullable=False, unique=True),
        sa.Column("external_id", sa.String(256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "scim_group_members",
        sa.Column("group_id", sa.String(32), sa.ForeignKey("scim_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("scim_group_members")
    op.drop_table("scim_groups")
    op.drop_index("ix_users_scim_external_id", "users")
    op.drop_column("users", "sessions_revoked_at")
    op.drop_column("users", "session_epoch")
    op.drop_column("users", "scim_active")
    op.drop_column("users", "scim_external_id")
