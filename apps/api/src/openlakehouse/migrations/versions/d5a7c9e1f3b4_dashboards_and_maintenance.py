"""dashboards, widgets, cached widget results; table maintenance log; saved_queries.updated_at

Revision ID: d5a7c9e1f3b4
Revises: c4e8a2b19d05
Create Date: 2026-10-12 09:00:00
"""

import sqlalchemy as sa
from alembic import op

revision = "d5a7c9e1f3b4"
down_revision = "c4e8a2b19d05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("saved_queries", sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True))
    op.create_table(
        "dashboards",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("project", sa.String(128), nullable=True),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("layout", sa.JSON(), nullable=False),
        sa.Column("parameters", sa.JSON(), nullable=False),
        sa.Column("template", sa.String(64), nullable=True),
        sa.Column("cache_ttl_s", sa.Integer(), nullable=True),
        sa.Column("refresh_cron", sa.String(128), nullable=True),
        sa.Column("refresh_timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("next_refresh_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_refresh_error", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dashboards_project", "dashboards", ["project"])
    op.create_index("ix_dashboards_next_refresh_at", "dashboards", ["next_refresh_at"])
    op.create_table(
        "dashboard_widgets",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("dashboard_id", sa.String(32), sa.ForeignKey("dashboards.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(128), nullable=False),
        sa.Column("saved_query_id", sa.String(32), nullable=True),
        sa.Column("sql", sa.Text(), nullable=True),
        sa.Column("engine", sa.String(16), nullable=False, server_default="duckdb"),
        sa.Column("chart", sa.JSON(), nullable=False),
        sa.Column("position", sa.JSON(), nullable=False),
        sa.Column("position_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_dashboard_widgets_dashboard_id", "dashboard_widgets", ["dashboard_id"])
    op.create_table(
        "dashboard_results",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "widget_id", sa.String(32), sa.ForeignKey("dashboard_widgets.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("params_key", sa.String(64), nullable=False),
        sa.Column("params", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("columns", sa.JSON(), nullable=False),
        sa.Column("rows", sa.JSON(), nullable=False),
        sa.Column("row_count", sa.Integer(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("elapsed_ms", sa.Integer(), nullable=True),
        sa.Column("refreshed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("refreshed_by", sa.String(64), nullable=False),
        sa.Column("refreshed_role", sa.String(16), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("widget_id", "params_key", name="uq_dashboard_results_widget_params"),
    )
    op.create_index("ix_dashboard_results_widget_id", "dashboard_results", ["widget_id"])
    op.create_table(
        "table_maintenance_log",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("table_ident", sa.String(256), nullable=False),
        sa.Column("run_id", sa.String(32), nullable=True),
        sa.Column("operation", sa.String(32), nullable=False),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_table_maintenance_log_table_ident", "table_maintenance_log", ["table_ident"])
    op.create_index("ix_table_maintenance_log_run_id", "table_maintenance_log", ["run_id"])
    op.create_index("ix_table_maintenance_log_at", "table_maintenance_log", ["at"])


def downgrade() -> None:
    op.drop_table("table_maintenance_log")
    op.drop_table("dashboard_results")
    op.drop_table("dashboard_widgets")
    op.drop_table("dashboards")
    op.drop_column("saved_queries", "updated_at")
