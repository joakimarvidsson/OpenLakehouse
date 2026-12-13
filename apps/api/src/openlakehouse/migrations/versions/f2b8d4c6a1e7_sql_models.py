"""SQL models per workspace project (ADR-0026)

Revision ID: f2b8d4c6a1e7
Revises: e7a4c2d9b1f0
Create Date: 2026-12-13 22:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "f2b8d4c6a1e7"
down_revision = "e7a4c2d9b1f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sql_models",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("project_id", sa.String(32), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(63), nullable=False),
        sa.Column("namespace", sa.String(63), nullable=False),
        sa.Column("sql", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("tests", sa.JSON(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("project_id", "name", name="uq_sql_models_project_name"),
    )
    op.create_index("ix_sql_models_project_id", "sql_models", ["project_id"])


def downgrade() -> None:
    op.drop_index("ix_sql_models_project_id", table_name="sql_models")
    op.drop_table("sql_models")
