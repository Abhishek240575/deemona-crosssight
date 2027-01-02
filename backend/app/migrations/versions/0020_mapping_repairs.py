"""Proposed repairs of stored mappings. Additive only.

A repair never touches the original: its result is a new mapping version with origin 'proposed'.

Revision ID: 0020_mapping_repairs
Revises: 0019_mapping_model
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0020_mapping_repairs"
down_revision = "0019_mapping_model"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_mapping_versions_origin", "mapping_versions", type_="check")
    op.create_check_constraint("ck_mapping_versions_origin", "mapping_versions", "origin IN ('original','proposed')")
    op.create_table(
        "mapping_repair_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("version_id", UUID(as_uuid=True), nullable=False),
        sa.Column("proposed_version_id", UUID(as_uuid=True)),
        # Kept when the incident is deleted: the repair belongs to the mapping.
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="SET NULL")),
        sa.Column("analysis_id", UUID(as_uuid=True)),
        sa.Column("input_key", sa.String(64), nullable=False),
        sa.Column("transformation", sa.Text, nullable=False, server_default=""),
        sa.Column("problem", sa.Text, nullable=False, server_default=""),
        sa.Column("facts", JSONB(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("repair_type", sa.String(40), nullable=False),
        sa.Column("reason", sa.Text, nullable=False, server_default=""),
        sa.Column("decision", JSONB(), nullable=False, server_default="{}"),
        sa.Column("result", JSONB(), nullable=False, server_default="{}"),
        sa.Column("checks", JSONB(), nullable=False, server_default="[]"),
        sa.Column("model", sa.String(60)),
        sa.Column("prompt_version", sa.String(40)),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_by_email", sa.String(320)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.ForeignKeyConstraint(["version_id", "tenant_id"], ["mapping_versions.id", "mapping_versions.tenant_id"], name="fk_mapping_repair_jobs_version"),
        sa.ForeignKeyConstraint(["proposed_version_id", "tenant_id"], ["mapping_versions.id", "mapping_versions.tenant_id"],
                                name="fk_mapping_repair_jobs_proposed"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_mapping_repair_jobs_id_tenant"),
        sa.CheckConstraint("status IN ('queued','running','needs_information','proposed','refused','failed')", name="ck_mapping_repair_jobs_status"),
        sa.CheckConstraint("(status = 'proposed') = (proposed_version_id IS NOT NULL)", name="ck_mapping_repair_jobs_proposed"),
    )
    op.create_index("ix_mapping_repair_jobs_tenant_created", "mapping_repair_jobs", ["tenant_id", "created_at"])
    op.create_index("ix_mapping_repair_jobs_version_id", "mapping_repair_jobs", ["version_id"])
    op.create_index("ix_mapping_repair_jobs_incident_id", "mapping_repair_jobs", ["incident_id"])
    op.create_table(
        "mapping_repair_changes",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("repair_id", UUID(as_uuid=True), nullable=False),
        sa.Column("transformation", sa.Text, nullable=False),
        sa.Column("field", sa.String(20), nullable=False),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("before", sa.Text, nullable=False),
        sa.Column("after", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("basis", sa.String(20), nullable=False),
        sa.Column("fault_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("evidence_ids", JSONB(), nullable=False, server_default="[]"),
        sa.Column("line", sa.Integer, nullable=False, server_default="0"),
        sa.ForeignKeyConstraint(["repair_id", "tenant_id"], ["mapping_repair_jobs.id", "mapping_repair_jobs.tenant_id"],
                                name="fk_mapping_repair_changes_repair", ondelete="CASCADE"),
    )
    op.create_index("ix_mapping_repair_changes_repair_id", "mapping_repair_changes", ["repair_id"])


def downgrade() -> None:
    op.drop_table("mapping_repair_changes")
    op.drop_table("mapping_repair_jobs")
    # NOT VALID: versions made by repairs cannot be deleted, so they stay when going back.
    op.drop_constraint("ck_mapping_versions_origin", "mapping_versions", type_="check")
    op.execute("ALTER TABLE mapping_versions ADD CONSTRAINT ck_mapping_versions_origin CHECK (origin IN ('original')) NOT VALID")
