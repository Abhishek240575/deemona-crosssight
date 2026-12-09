"""Remediation: delivery settings, actions with approval state, and their execution trail; incident
escalation level. Additive only; downgrade drops exactly what upgrade added.

Revision ID: 0006_remediation
Revises: 0005_tenant_sso
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0006_remediation"
down_revision = "0005_tenant_sso"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "remediation_settings",
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), primary_key=True),
        sa.Column("webhook_format", sa.String(20), nullable=False, server_default="generic"),
        sa.Column("support_webhook_ciphertext", sa.Text),
        sa.Column("escalation_webhook_ciphertext", sa.Text),
        sa.Column("ticket_webhook_ciphertext", sa.Text),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_table(
        "remediation_actions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("action_type", sa.String(40), nullable=False),
        sa.Column("params", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("source", sa.String(20), nullable=False, server_default="manual"),
        sa.Column("status", sa.String(30), nullable=False, server_default="proposed"),
        sa.Column("requested_by_user_id", UUID(as_uuid=True)),
        sa.Column("requested_by_email", sa.String(320)),
        sa.Column("decided_by_user_id", UUID(as_uuid=True)),
        sa.Column("decided_by_email", sa.String(320)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("decision_note", sa.Text),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("executed_at", sa.DateTime(timezone=True)),
        sa.Column("result", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", sa.Text),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("verification", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("ticket_number", sa.Integer),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "ticket_number", name="uq_remediation_ticket_number"),
    )
    op.create_index("ix_remediation_actions_tenant_id", "remediation_actions", ["tenant_id"])
    op.create_index("ix_remediation_actions_incident_id", "remediation_actions", ["incident_id"])
    op.create_table(
        "remediation_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("action_id", UUID(as_uuid=True), sa.ForeignKey("remediation_actions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("actor_email", sa.String(320)),
        sa.Column("details", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_remediation_events_action_id", "remediation_events", ["action_id"])
    op.add_column("incidents", sa.Column("escalation_level", sa.Integer, nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("incidents", "escalation_level")
    op.drop_index("ix_remediation_events_action_id", table_name="remediation_events")
    op.drop_table("remediation_events")
    op.drop_index("ix_remediation_actions_incident_id", table_name="remediation_actions")
    op.drop_index("ix_remediation_actions_tenant_id", table_name="remediation_actions")
    op.drop_table("remediation_actions")
    op.drop_table("remediation_settings")
