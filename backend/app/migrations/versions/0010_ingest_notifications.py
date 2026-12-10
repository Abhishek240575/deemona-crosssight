"""Notifications after automatic investigations: two switches on remediation_settings and delivery
status on ingestion_jobs. Additive only; downgrade drops exactly these columns.

Revision ID: 0010_ingest_notifications
Revises: 0009_iics_auto_import
"""

import sqlalchemy as sa
from alembic import op

revision = "0010_ingest_notifications"
down_revision = "0009_iics_auto_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("remediation_settings", sa.Column("notify_auto_investigations", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("remediation_settings", sa.Column("notify_repeats", sa.Boolean, nullable=False, server_default=sa.false()))
    op.add_column("ingestion_jobs", sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("ingestion_jobs", sa.Column("notify_error", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("ingestion_jobs", "notify_error")
    op.drop_column("ingestion_jobs", "notified_at")
    op.drop_column("remediation_settings", "notify_repeats")
    op.drop_column("remediation_settings", "notify_auto_investigations")
