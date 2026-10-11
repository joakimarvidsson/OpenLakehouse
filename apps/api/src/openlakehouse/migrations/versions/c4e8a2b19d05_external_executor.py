"""pipeline_runs: execution backend and external (Dagster) run id

Revision ID: c4e8a2b19d05
Revises: b7d2f4a61c03
Create Date: 2026-10-11 21:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "c4e8a2b19d05"
down_revision = "b7d2f4a61c03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("executor", sa.String(16), nullable=True))
    op.add_column("pipeline_runs", sa.Column("external_run_id", sa.String(64), nullable=True))
    op.create_index("ix_pipeline_runs_external_run_id", "pipeline_runs", ["external_run_id"])


def downgrade() -> None:
    op.drop_index("ix_pipeline_runs_external_run_id", "pipeline_runs")
    op.drop_column("pipeline_runs", "external_run_id")
    op.drop_column("pipeline_runs", "executor")
