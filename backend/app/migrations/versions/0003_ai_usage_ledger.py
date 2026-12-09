"""AI usage ledger: one row per Claude call, kept even when the incident is deleted, so the
AI cost dashboard stays complete. Backfilled from existing analyses.

Revision ID: 0003_ai_usage_ledger
Revises: 0002_enterprise_foundation
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0003_ai_usage_ledger"
down_revision = "0002_enterprise_foundation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_usage_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        # No foreign keys: the ledger outlives deleted incidents and users.
        sa.Column("incident_id", UUID(as_uuid=True)),
        sa.Column("analysis_id", UUID(as_uuid=True), unique=True),
        sa.Column("user_id", UUID(as_uuid=True)),
        sa.Column("purpose", sa.String(40), nullable=False, server_default="incident_analysis"),
        sa.Column("model", sa.String(60), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ai_usage_tenant_created", "ai_usage_events", ["tenant_id", "created_at"])
    op.execute(
        """
        INSERT INTO ai_usage_events (tenant_id, incident_id, analysis_id, purpose, model, status,
                                     input_tokens, output_tokens, created_at)
        SELECT i.tenant_id, a.incident_id, a.id, 'incident_analysis', a.model, a.status,
               a.input_tokens, a.output_tokens, a.created_at
        FROM analyses a JOIN incidents i ON i.id = a.incident_id
        """
    )


def downgrade() -> None:
    op.drop_index("ix_ai_usage_tenant_created", table_name="ai_usage_events")
    op.drop_table("ai_usage_events")
