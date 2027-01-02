"""Deployment requests, approvals and their audit trail. Additive only.

The database itself refuses an approval by the requester or the author for production, a deployment that
moves on without enough approvals of exactly its file, and a success without evidence.

Revision ID: 0022_deployments
Revises: 0021_mapping_validation
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0022_deployments"
down_revision = "0021_mapping_validation"
branch_labels = None
depends_on = None

OPEN = "status IN ('awaiting_approval','approved','released')"


def upgrade() -> None:
    now = sa.func.now()
    op.create_table(
        "deployment_jobs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("repair_id", UUID(as_uuid=True), nullable=False),
        sa.Column("asset_id", UUID(as_uuid=True), nullable=False),
        sa.Column("rollback_of", UUID(as_uuid=True)),
        sa.Column("environment_kind", sa.String(20), nullable=False),
        sa.Column("environment", sa.String(200), nullable=False),
        sa.Column("repository", sa.String(300), nullable=False),
        sa.Column("folder", sa.String(300), nullable=False),
        sa.Column("file_id", UUID(as_uuid=True), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("high_risk", sa.Boolean, nullable=False),
        sa.Column("risks", JSONB(), nullable=False, server_default="[]"),
        sa.Column("approvals_needed", sa.Integer, nullable=False),
        sa.Column("impact", JSONB(), nullable=False, server_default="{}"),
        sa.Column("comment", sa.Text, nullable=False, server_default=""),
        sa.Column("author_user_id", UUID(as_uuid=True)),
        sa.Column("requested_by_user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("requested_by_email", sa.String(320)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("status_reason", sa.Text, nullable=False, server_default=""),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("backup_file_id", UUID(as_uuid=True)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("result_file_id", UUID(as_uuid=True)),
        sa.Column("result", JSONB(), nullable=False, server_default="{}"),
        sa.Column("execution", JSONB(), nullable=False, server_default="{}"),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.ForeignKeyConstraint(["repair_id", "tenant_id"], ["mapping_repair_jobs.id", "mapping_repair_jobs.tenant_id"], name="fk_deployment_jobs_repair"),
        sa.ForeignKeyConstraint(["asset_id", "tenant_id"], ["mapping_assets.id", "mapping_assets.tenant_id"], name="fk_deployment_jobs_asset"),
        *(sa.ForeignKeyConstraint([c, "tenant_id"], ["mapping_files.id", "mapping_files.tenant_id"], name=f"fk_deployment_jobs_{c}")
          for c in ("file_id", "backup_file_id", "result_file_id")),
        sa.UniqueConstraint("id", "tenant_id", name="uq_deployment_jobs_id_tenant"),
        sa.ForeignKeyConstraint(["rollback_of", "tenant_id"], ["deployment_jobs.id", "deployment_jobs.tenant_id"], name="fk_deployment_jobs_rollback"),
        sa.CheckConstraint("(kind = 'rollback') = (rollback_of IS NOT NULL) AND kind IN ('repair','rollback')", name="ck_deployment_jobs_kind"),
        sa.CheckConstraint("environment_kind IN ('production','non_production')", name="ck_deployment_jobs_environment"),
        sa.CheckConstraint("approvals_needed >= CASE WHEN high_risk AND environment_kind = 'production' THEN 2 ELSE 1 END", name="ck_deployment_jobs_approvals"),
        sa.CheckConstraint("status IN ('awaiting_approval','approved','released','succeeded','failed','rejected','cancelled','invalidated')", name="ck_deployment_jobs_status"),
        sa.CheckConstraint("status <> 'succeeded' OR (result_file_id IS NOT NULL AND released_at IS NOT NULL)", name="ck_deployment_jobs_evidence"),
        sa.CheckConstraint("status NOT IN ('released','succeeded','failed') OR environment_kind <> 'production' OR backup_file_id IS NOT NULL",
                           name="ck_deployment_jobs_backup"),
    )
    op.create_index("ix_deployment_jobs_tenant_created", "deployment_jobs", ["tenant_id", "created_at"])
    op.create_index("ix_deployment_jobs_repair_id", "deployment_jobs", ["repair_id"])
    op.create_index("uq_deployment_jobs_open", "deployment_jobs", ["asset_id", "repository", "folder"], unique=True, postgresql_where=sa.text(OPEN))
    op.create_table(
        "deployment_approvals",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("deployment_id", UUID(as_uuid=True), nullable=False),
        sa.Column("decision", sa.String(10), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("environment", sa.String(200), nullable=False),
        sa.Column("comment", sa.Text, nullable=False),
        sa.Column("validation", JSONB(), nullable=False, server_default="{}"),
        sa.Column("user_id", UUID(as_uuid=True), nullable=False),
        sa.Column("user_email", sa.String(320)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.ForeignKeyConstraint(["deployment_id", "tenant_id"], ["deployment_jobs.id", "deployment_jobs.tenant_id"], name="fk_deployment_approvals_job"),
        sa.UniqueConstraint("deployment_id", "user_id", name="uq_deployment_approvals_user"),
        sa.CheckConstraint("decision IN ('approved','rejected')", name="ck_deployment_approvals_decision"),
    )
    op.create_table(
        "deployment_audit",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("deployment_id", UUID(as_uuid=True), nullable=False),
        sa.Column("event", sa.String(40), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("details", JSONB(), nullable=False, server_default="{}"),
        sa.Column("user_id", UUID(as_uuid=True)),
        sa.Column("user_email", sa.String(320)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=now),
        sa.ForeignKeyConstraint(["deployment_id", "tenant_id"], ["deployment_jobs.id", "deployment_jobs.tenant_id"], name="fk_deployment_audit_job"),
    )
    op.create_index("ix_deployment_audit_deployment_id", "deployment_audit", ["deployment_id", "id"])
    for table in ("deployment_approvals", "deployment_audit"):
        op.execute(f"CREATE TRIGGER {table}_unchangeable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION mapping_store_unchangeable()")
    op.execute("CREATE TRIGGER deployment_jobs_undeletable BEFORE DELETE ON deployment_jobs FOR EACH ROW EXECUTE FUNCTION mapping_store_unchangeable()")
    op.execute("""
        CREATE FUNCTION deployment_approval_guard() RETURNS trigger AS $$
        DECLARE j deployment_jobs;
        BEGIN
            SELECT * INTO j FROM deployment_jobs WHERE id = NEW.deployment_id FOR UPDATE;
            IF j.status <> 'awaiting_approval' THEN RAISE EXCEPTION 'deployment is not awaiting approval'; END IF;
            IF NEW.sha256 <> j.sha256 OR NEW.environment <> j.environment THEN RAISE EXCEPTION 'approval is for another file or environment'; END IF;
            IF NEW.decision = 'approved' AND j.environment_kind = 'production'
               AND (NEW.user_id = j.requested_by_user_id OR NEW.user_id IS NOT DISTINCT FROM j.author_user_id) THEN
                RAISE EXCEPTION 'a second person must approve a production deployment';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql""")
    op.execute("CREATE TRIGGER deployment_approvals_guard BEFORE INSERT ON deployment_approvals FOR EACH ROW EXECUTE FUNCTION deployment_approval_guard()")
    op.execute("""
        CREATE FUNCTION deployment_job_guard() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.status <> 'awaiting_approval' THEN RAISE EXCEPTION 'a deployment starts by awaiting approval'; END IF;
                RETURN NEW;
            END IF;
            IF (NEW.tenant_id, NEW.kind, NEW.repair_id, NEW.asset_id, NEW.environment_kind, NEW.environment, NEW.repository, NEW.folder, NEW.file_id, NEW.sha256,
                NEW.high_risk, NEW.approvals_needed, NEW.requested_by_user_id)
               IS DISTINCT FROM
               (OLD.tenant_id, OLD.kind, OLD.repair_id, OLD.asset_id, OLD.environment_kind, OLD.environment, OLD.repository, OLD.folder, OLD.file_id, OLD.sha256,
                OLD.high_risk, OLD.approvals_needed, OLD.requested_by_user_id)
               OR NEW.author_user_id IS DISTINCT FROM OLD.author_user_id OR NEW.rollback_of IS DISTINCT FROM OLD.rollback_of THEN
                RAISE EXCEPTION 'what was asked for cannot be changed';
            END IF;
            IF NEW.status <> OLD.status AND NOT (
                (OLD.status = 'awaiting_approval' AND NEW.status IN ('approved','rejected','cancelled','invalidated'))
                OR (OLD.status = 'approved' AND NEW.status IN ('released','cancelled','invalidated'))
                OR (OLD.status = 'released' AND NEW.status IN ('succeeded','failed'))) THEN
                RAISE EXCEPTION 'a deployment cannot go from % to %', OLD.status, NEW.status;
            END IF;
            IF NEW.status IN ('approved','released','succeeded','failed') AND
               (SELECT count(*) FROM deployment_approvals a WHERE a.deployment_id = NEW.id AND a.decision = 'approved' AND a.sha256 = NEW.sha256) < NEW.approvals_needed THEN
                RAISE EXCEPTION 'this deployment does not have the approvals it needs';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql""")
    op.execute("CREATE TRIGGER deployment_jobs_guard BEFORE INSERT OR UPDATE ON deployment_jobs FOR EACH ROW EXECUTE FUNCTION deployment_job_guard()")


def downgrade() -> None:
    op.drop_table("deployment_audit")
    op.drop_table("deployment_approvals")
    op.drop_table("deployment_jobs")
    op.execute("DROP FUNCTION deployment_approval_guard()")
    op.execute("DROP FUNCTION deployment_job_guard()")
