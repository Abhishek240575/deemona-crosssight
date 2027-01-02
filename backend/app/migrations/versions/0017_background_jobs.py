"""Recoverable background jobs, the Change Approver role, and the original file of converted uploads.
Additive only.

Revision ID: 0017_background_jobs
Revises: 0016_evidence_based_rca
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0017_background_jobs"
down_revision = "0016_evidence_based_rca"
branch_labels = None
depends_on = None

_OLD = "role IN ('super_admin','tenant_admin','data_engineering_analyst','etl_operations_operator','read_only_auditor')"
_NEW = ("role IN ('super_admin','tenant_admin','data_engineering_analyst','etl_operations_operator',"
        "'change_approver','read_only_auditor')")


def _role_check(condition: str) -> None:
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.create_check_constraint("ck_users_role", "users", condition)


def upgrade() -> None:
    op.create_table(
        "background_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE")),
        sa.Column("payload", JSONB(), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(20), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("error", sa.Text),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_background_jobs_tenant_id", "background_jobs", ["tenant_id"])
    op.create_index("ix_background_jobs_incident_id", "background_jobs", ["incident_id"])
    op.create_index("ix_background_jobs_status_created", "background_jobs", ["status", "created_at"])
    op.add_column("incidents", sa.Column("source_format", sa.String(10), nullable=False, server_default="text"))
    op.add_column("incidents", sa.Column("original_upload", sa.LargeBinary))
    _role_check(_NEW)


def downgrade() -> None:
    # The old schema has no such role; read-only is the closest that grants nothing extra.
    op.execute("UPDATE users SET role = 'read_only_auditor' WHERE role = 'change_approver'")
    _role_check(_OLD)
    op.drop_column("incidents", "original_upload")
    op.drop_column("incidents", "source_format")
    op.drop_table("background_jobs")
