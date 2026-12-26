"""groups whose members may read a restricted schema (ADR-0114)

Revision ID: a7c9e1b3d5f2
Revises: e4a6c8d0f2b3
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "a7c9e1b3d5f2"
down_revision = "e4a6c8d0f2b3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schema_group_shares",
        sa.Column(
            "schema", sa.String(63), sa.ForeignKey("restricted_schemas.name", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("group_id", sa.String(32), sa.ForeignKey("scim_groups.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_schema_group_shares_group_id", "schema_group_shares", ["group_id"])


def downgrade() -> None:
    op.drop_table("schema_group_shares")  # members lose the access: the version before looks at people only
