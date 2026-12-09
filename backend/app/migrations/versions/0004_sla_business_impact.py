"""SLA & Business Impact: per-pipeline SLA configuration, and the failure/recovery timeline on
incidents. Additive only; downgrade drops exactly what upgrade added.

Revision ID: 0004_sla_business_impact
Revises: 0003_ai_usage_ledger
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0004_sla_business_impact"
down_revision = "0003_ai_usage_ledger"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pipeline_slas",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("pipeline_name", sa.String(300), nullable=False),
        sa.Column("criticality", sa.String(20), nullable=False, server_default="medium"),
        sa.Column("timezone", sa.String(64), nullable=False, server_default="UTC"),
        sa.Column("window_start", sa.String(5)),
        sa.Column("window_end", sa.String(5)),
        sa.Column("deadline", sa.String(5), nullable=False),
        sa.Column("at_risk_minutes", sa.Integer, nullable=False, server_default="60"),
        sa.Column("business_owner", sa.String(200), nullable=False, server_default=""),
        sa.Column("business_owner_email", sa.String(320)),
        sa.Column("business_service", sa.String(500), nullable=False, server_default=""),
        sa.Column("escalation_rules", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "platform", "pipeline_name", name="uq_pipeline_slas_tenant_pipeline"),
    )
    op.create_index("ix_pipeline_slas_tenant_id", "pipeline_slas", ["tenant_id"])
    op.add_column("incidents", sa.Column("failed_at", sa.DateTime(timezone=True)))
    op.add_column("incidents", sa.Column("recovered_at", sa.DateTime(timezone=True)))
    op.add_column("incidents", sa.Column("impact_explanation", JSONB))


def downgrade() -> None:
    op.drop_column("incidents", "impact_explanation")
    op.drop_column("incidents", "recovered_at")
    op.drop_column("incidents", "failed_at")
    op.drop_index("ix_pipeline_slas_tenant_id", table_name="pipeline_slas")
    op.drop_table("pipeline_slas")
