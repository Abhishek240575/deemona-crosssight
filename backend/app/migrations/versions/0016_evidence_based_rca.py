"""Evidence-based RCA: what each log record is, results of validation checks, and structured
incident resolutions (suggested vs confirmed cause, recommended vs applied fix, outcome).
Additive only; downgrade drops exactly what this adds. Existing resolution notes stay as they are.

Revision ID: 0016_evidence_based_rca
Revises: 0015_mapping_definition
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0016_evidence_based_rca"
down_revision = "0015_mapping_definition"
branch_labels = None
depends_on = None


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("analysis_id", UUID(as_uuid=True), sa.ForeignKey("analyses.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_email", sa.String(320), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade() -> None:
    op.add_column("log_events", sa.Column("kind", sa.String(20), nullable=False, server_default="log"))
    op.create_table(
        "rca_validation_results",
        *_common(),
        sa.Column("check_key", sa.String(40), nullable=False),
        sa.Column("check_text", sa.Text(), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("finding", sa.Text(), nullable=False, server_default=""),
    )
    op.create_table(
        "incident_resolutions",
        *_common(),
        sa.Column("suggested_root_cause", sa.Text(), nullable=True),
        sa.Column("suggested_evidence_status", sa.String(30), nullable=True),
        sa.Column("recommended_solution", JSONB(), nullable=False, server_default="[]"),
        sa.Column("confirmed_root_cause", sa.Text(), nullable=False),
        sa.Column("cause_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("cause_match", sa.String(20), nullable=False),
        sa.Column("applied_solution", sa.Text(), nullable=False),
        sa.Column("solution_match", sa.String(20), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("outcome_evidence", sa.Text(), nullable=False, server_default=""),
        sa.Column("minutes_to_resolve", sa.Integer(), nullable=True),
        sa.Column("minutes_source", sa.String(20), nullable=True),
    )
    for table in ("rca_validation_results", "incident_resolutions"):
        op.create_index(f"ix_{table}_incident_created", table, ["incident_id", "created_at"])
        op.create_index(f"ix_{table}_tenant_created", table, ["tenant_id", "created_at"])


def downgrade() -> None:
    for table in ("incident_resolutions", "rca_validation_results"):
        op.drop_index(f"ix_{table}_tenant_created", table_name=table)
        op.drop_index(f"ix_{table}_incident_created", table_name=table)
        op.drop_table(table)
    op.drop_column("log_events", "kind")
