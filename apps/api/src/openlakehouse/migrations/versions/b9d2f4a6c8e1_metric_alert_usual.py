"""the usual range of a metric, on alerts for unusual values (ADR-0107)

Revision ID: b9d2f4a6c8e1
Revises: a7c9e1b3d5f8
Create Date: 2026-12-26
"""

import sqlalchemy as sa
from alembic import op

revision = "b9d2f4a6c8e1"
down_revision = "a7c9e1b3d5f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("metric_alerts", sa.Column("usual", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.execute("DELETE FROM metric_alerts WHERE measure = 'unusual'")  # the version before cannot read them
    op.drop_column("metric_alerts", "usual")
