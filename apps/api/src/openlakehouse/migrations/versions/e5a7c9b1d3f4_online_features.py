"""newest values of feature views for low latency reads (ADR-0258)

Revision ID: e5a7c9b1d3f4
Revises: d4f6a8c0e2b1
Create Date: 2026-12-28 07:45:00
"""

import sqlalchemy as sa
from alembic import op

revision = "e5a7c9b1d3f4"
down_revision = "d4f6a8c0e2b1"
branch_labels = None
depends_on = None

COLUMNS = (
    ("online_at", sa.DateTime(timezone=True)),
    ("online_entities", sa.Integer()),
    ("online_snapshot_id", sa.BigInteger()),
)


def upgrade() -> None:
    with op.batch_alter_table("feature_views") as batch:
        for name, kind in COLUMNS:
            batch.add_column(sa.Column(name, kind, nullable=True))
    op.create_table(
        "online_features",
        sa.Column("view_id", sa.String(32), sa.ForeignKey("feature_views.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("entity", sa.String(256), primary_key=True),
        sa.Column("event_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("values", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("online_features")
    with op.batch_alter_table("feature_views") as batch:
        for name, _ in reversed(COLUMNS):
            batch.drop_column(name)
