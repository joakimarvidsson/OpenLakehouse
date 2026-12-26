"""people who may read a restricted schema (ADR-0110)

Revision ID: c1e3a5b7d9f0
Revises: b9d2f4a6c8e1
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "c1e3a5b7d9f0"
down_revision = "b9d2f4a6c8e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "schema_shares",
        sa.Column(
            "schema", sa.String(63), sa.ForeignKey("restricted_schemas.name", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("user_id", sa.String(32), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    with op.batch_alter_table("catalog_principals") as t:  # one more role for each schema that is shared
        t.alter_column("roles", type_=sa.Text(), existing_type=sa.String(128), existing_nullable=False)
    op.create_index("ix_schema_shares_user_id", "schema_shares", ["user_id"])


def downgrade() -> None:
    op.execute(
        "UPDATE catalog_principals SET roles = '' WHERE roles LIKE '%olh_schema_%'"
    )  # assigned again on next use
    with op.batch_alter_table("catalog_principals") as t:
        t.alter_column("roles", type_=sa.String(128), existing_type=sa.Text(), existing_nullable=False)
    op.drop_table("schema_shares")  # nobody keeps access: sessions of the version before ask for the readers' role only
