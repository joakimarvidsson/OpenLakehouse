"""orchestration: schedules, backfills, retries

Revision ID: a1c3e5f70902
Revises: 6e666ee70708
Create Date: 2026-10-11 16:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "a1c3e5f70902"
down_revision = "6e666ee70708"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pipeline_runs", sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"))
    op.add_column("pipeline_runs", sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("pipeline_runs", sa.Column("max_retries", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("pipeline_runs", sa.Column("retry_delay_s", sa.Integer(), nullable=False, server_default="60"))
    op.add_column("pipeline_runs", sa.Column("retry_of", sa.String(32), nullable=True))
    op.add_column("pipeline_runs", sa.Column("not_before", sa.DateTime(timezone=True), nullable=True))
    op.add_column("pipeline_runs", sa.Column("schedule_id", sa.String(32), nullable=True))
    op.add_column("pipeline_runs", sa.Column("backfill_id", sa.String(32), nullable=True))
    op.add_column("pipeline_runs", sa.Column("backfill_index", sa.Integer(), nullable=True))
    op.create_index("ix_pipeline_runs_retry_of", "pipeline_runs", ["retry_of"])
    op.create_index("ix_pipeline_runs_schedule_id", "pipeline_runs", ["schedule_id"])
    op.create_index("ix_pipeline_runs_backfill_id", "pipeline_runs", ["backfill_id"])

    op.create_table(
        "pipeline_schedules",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False, unique=True),
        sa.Column("pipeline", sa.String(128), nullable=False),
        sa.Column("cron", sa.String(128), nullable=False),
        sa.Column("timezone", sa.String(64), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("retry_delay_s", sa.Integer(), nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_id", sa.String(32), nullable=True),
        sa.Column("last_fired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("skipped_count", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_pipeline_schedules_pipeline", "pipeline_schedules", ["pipeline"])
    op.create_index("ix_pipeline_schedules_next_run_at", "pipeline_schedules", ["next_run_at"])

    op.create_table(
        "pipeline_backfills",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("pipeline", sa.String(128), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("start_param", sa.String(64), nullable=False),
        sa.Column("end_param", sa.String(64), nullable=False),
        sa.Column("windows", sa.JSON(), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("max_retries", sa.Integer(), nullable=False),
        sa.Column("retry_delay_s", sa.Integer(), nullable=False),
        sa.Column("completed", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_pipeline_backfills_pipeline", "pipeline_backfills", ["pipeline"])
    op.create_index("ix_pipeline_backfills_status", "pipeline_backfills", ["status"])


def downgrade() -> None:
    op.drop_table("pipeline_backfills")
    op.drop_table("pipeline_schedules")
    for ix in ("retry_of", "schedule_id", "backfill_id"):
        op.drop_index(f"ix_pipeline_runs_{ix}", "pipeline_runs")
    for col in (
        "backfill_index",
        "backfill_id",
        "schedule_id",
        "not_before",
        "retry_of",
        "retry_delay_s",
        "max_retries",
        "attempt",
        "trigger",
    ):
        op.drop_column("pipeline_runs", col)
