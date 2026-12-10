"""Incident Copilot: an AI Assistant conversation can belong to one incident. Additive only;
downgrade drops exactly this column.

Revision ID: 0011_incident_copilot
Revises: 0010_ingest_notifications
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0011_incident_copilot"
down_revision = "0010_ingest_notifications"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assistant_conversations",
                  sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=True))
    op.create_index("ix_assistant_conversations_incident_id", "assistant_conversations", ["incident_id"])


def downgrade() -> None:
    op.drop_index("ix_assistant_conversations_incident_id", table_name="assistant_conversations")
    op.drop_column("assistant_conversations", "incident_id")
