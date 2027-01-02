"""Validation results, test evidence and regression cases for mapping repairs. Additive only.

Results are only ever added. A result for PowerCenter or a test run can't exist without its evidence.

Revision ID: 0021_mapping_validation
Revises: 0020_mapping_repairs
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0021_mapping_validation"
down_revision = "0020_mapping_repairs"
branch_labels = None
depends_on = None

_WHO = lambda: (sa.Column("created_by_user_id", UUID(as_uuid=True)), sa.Column("created_by_email", sa.String(320)),  # noqa: E731
                sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def upgrade() -> None:
    op.create_table(
        "mapping_regression_cases",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("asset_id", UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("transformation", sa.Text, nullable=False),
        sa.Column("port", sa.Text, nullable=False),
        sa.Column("inputs", JSONB(), nullable=False, server_default="{}"),
        sa.Column("expected_kind", sa.String(10), nullable=False),
        sa.Column("expected", sa.Text),
        sa.Column("archived_at", sa.DateTime(timezone=True)),
        *_WHO(),
        sa.ForeignKeyConstraint(["asset_id", "tenant_id"], ["mapping_assets.id", "mapping_assets.tenant_id"], name="fk_mapping_regression_cases_asset"),
        sa.CheckConstraint("expected_kind IN ('value','null','error')", name="ck_mapping_regression_cases_kind"),
        sa.CheckConstraint("(expected_kind = 'value') = (expected IS NOT NULL)", name="ck_mapping_regression_cases_expected"),
    )
    op.create_index("ix_mapping_regression_cases_asset_id", "mapping_regression_cases", ["asset_id"])
    op.create_table(
        "mapping_test_runs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("repair_id", UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("environment", sa.String(200), nullable=False),
        sa.Column("filename", sa.Text, nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("file_id", UUID(as_uuid=True)),
        sa.Column("facts", JSONB(), nullable=False, server_default="{}"),
        *_WHO(),
        sa.ForeignKeyConstraint(["repair_id", "tenant_id"], ["mapping_repair_jobs.id", "mapping_repair_jobs.tenant_id"], name="fk_mapping_test_runs_repair"),
        sa.ForeignKeyConstraint(["file_id", "tenant_id"], ["mapping_files.id", "mapping_files.tenant_id"], name="fk_mapping_test_runs_file"),
        sa.UniqueConstraint("id", "repair_id", name="uq_mapping_test_runs_id_repair"),
        sa.CheckConstraint("kind IN ('import','run')", name="ck_mapping_test_runs_kind"),
    )
    op.create_index("ix_mapping_test_runs_repair_id", "mapping_test_runs", ["repair_id"])
    op.create_table(
        "mapping_validation_results",
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("repair_id", UUID(as_uuid=True), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),  # the proposed file this result is about
        sa.Column("level", sa.String(4), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("items", JSONB(), nullable=False, server_default="[]"),
        sa.Column("validator_version", sa.String(40), nullable=False),
        sa.Column("test_run_id", UUID(as_uuid=True)),
        *_WHO(),
        sa.ForeignKeyConstraint(["repair_id", "tenant_id"], ["mapping_repair_jobs.id", "mapping_repair_jobs.tenant_id"], name="fk_mapping_validation_results_repair"),
        sa.ForeignKeyConstraint(["test_run_id", "repair_id"], ["mapping_test_runs.id", "mapping_test_runs.repair_id"], name="fk_mapping_validation_results_run"),
        sa.CheckConstraint("level IN ('V1','V2','V3','V4','V5','R')", name="ck_mapping_validation_results_level"),
        sa.CheckConstraint("status IN ('passed','failed','incomplete')", name="ck_mapping_validation_results_status"),
        sa.CheckConstraint("(level IN ('V4','V5')) = (test_run_id IS NOT NULL)", name="ck_mapping_validation_results_evidence"),
    )
    op.create_index("ix_mapping_validation_results_repair", "mapping_validation_results", ["repair_id", "level", "id"])
    for table in ("mapping_test_runs", "mapping_validation_results"):
        op.execute(f"CREATE TRIGGER {table}_unchangeable BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION mapping_store_unchangeable()")


def downgrade() -> None:
    op.drop_table("mapping_validation_results")
    op.drop_table("mapping_test_runs")
    op.drop_table("mapping_regression_cases")
