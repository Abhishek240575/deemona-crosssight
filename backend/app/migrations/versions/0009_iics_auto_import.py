"""Automatic IICS import: polling settings and status on connectors. Additive only (new nullable or
defaulted columns); downgrade drops exactly these columns.

Revision ID: 0009_iics_auto_import
Revises: 0008_ingestion
"""

import sqlalchemy as sa
from alembic import op

revision = "0009_iics_auto_import"
down_revision = "0008_ingestion"
branch_labels = None
depends_on = None

def _columns() -> list[sa.Column]:
    return [
        sa.Column("auto_import", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("poll_interval_minutes", sa.Integer, nullable=False, server_default="10"),
        sa.Column("auto_import_since", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_polled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_poll_error", sa.Text, nullable=True),
        sa.Column("last_poll_imported", sa.Integer, nullable=False, server_default="0"),
    ]


def upgrade() -> None:
    for col in _columns():
        op.add_column("connectors", col)


def downgrade() -> None:
    for col in reversed(_columns()):
        op.drop_column("connectors", col.name)
