"""Automatic log ingestion: per-tenant ingestion tokens (hashed) and ingestion jobs. Additive only;
downgrade drops exactly these tables.

Revision ID: 0008_ingestion
Revises: 0007_assistant
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0008_ingestion"
down_revision = "0007_assistant"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ingestion_tokens",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("token_prefix", sa.String(20), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_by_user_id", UUID(as_uuid=True), nullable=True),
        sa.Column("created_by_email", sa.String(320), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by_email", sa.String(320), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_ingestion_tokens_tenant_id", "ingestion_tokens", ["tenant_id"])
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("token_id", UUID(as_uuid=True), sa.ForeignKey("ingestion_tokens.id"), nullable=True),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False, server_default="0"),
        sa.Column("filename", sa.String(300), nullable=True),
        sa.Column("source_metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="SET NULL"), nullable=True),
        sa.Column("duplicate_of_incident_id", UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(30), nullable=False, server_default="received"),
        sa.Column("status_detail", sa.Text, nullable=True),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_ingestion_jobs_tenant_key"),
    )
    op.create_index("ix_ingestion_jobs_tenant_created", "ingestion_jobs", ["tenant_id", "created_at"])
    op.create_index("ix_ingestion_jobs_status_next", "ingestion_jobs", ["status", "next_attempt_at"])
    op.create_index("ix_ingestion_jobs_token_created", "ingestion_jobs", ["token_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_ingestion_jobs_token_created", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_status_next", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_tenant_created", table_name="ingestion_jobs")
    op.drop_table("ingestion_jobs")
    op.drop_index("ix_ingestion_tokens_tenant_id", table_name="ingestion_tokens")
    op.drop_table("ingestion_tokens")
