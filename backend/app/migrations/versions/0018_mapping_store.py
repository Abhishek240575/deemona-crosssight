"""Mapping exports kept unchanged, with numbered versions per mapping. Additive only.

Files and versions can be added but never changed or deleted (trigger), so a stored original is
always what was uploaded. Composite foreign keys keep every row inside one tenant.

Revision ID: 0018_mapping_store
Revises: 0017_background_jobs
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0018_mapping_store"
down_revision = "0017_background_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "mapping_files",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("filename", sa.String(300), nullable=False),
        sa.Column("content", sa.LargeBinary, nullable=False),
        sa.Column("stored_bytes", sa.Integer, nullable=False),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "sha256", name="uq_mapping_files_tenant_sha256"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_mapping_files_id_tenant"),
    )
    op.create_table(
        "mapping_assets",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("platform", sa.String(20), nullable=False),
        sa.Column("repository", sa.String(300), nullable=False, server_default=""),
        sa.Column("folder", sa.String(300), nullable=False, server_default=""),
        sa.Column("name", sa.String(300), nullable=False),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("tenant_id", "platform", "repository", "folder", "name", name="uq_mapping_assets_identity"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_mapping_assets_id_tenant"),
    )
    op.create_table(
        "mapping_versions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("asset_id", UUID(as_uuid=True), nullable=False),
        sa.Column("file_id", UUID(as_uuid=True), nullable=False),
        sa.Column("version_no", sa.Integer, nullable=False),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("details", JSONB(), nullable=False, server_default="{}"),
        sa.Column("created_by_user_id", UUID(as_uuid=True)),
        sa.Column("created_by_email", sa.String(320)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["asset_id", "tenant_id"], ["mapping_assets.id", "mapping_assets.tenant_id"],
                                name="fk_mapping_versions_asset"),
        sa.ForeignKeyConstraint(["file_id", "tenant_id"], ["mapping_files.id", "mapping_files.tenant_id"],
                                name="fk_mapping_versions_file"),
        sa.UniqueConstraint("asset_id", "version_no", name="uq_mapping_versions_number"),
        sa.UniqueConstraint("asset_id", "file_id", name="uq_mapping_versions_file"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_mapping_versions_id_tenant"),
        sa.CheckConstraint("origin IN ('original')", name="ck_mapping_versions_origin"),
    )
    op.execute(
        """
        CREATE FUNCTION mapping_store_unchangeable() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% rows cannot be changed or deleted', TG_TABLE_NAME;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in ("mapping_files", "mapping_versions"):
        op.execute(f"CREATE TRIGGER {table}_unchangeable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION mapping_store_unchangeable()")

    op.add_column("incidents", sa.Column("mapping_version_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_incidents_mapping_version", "incidents", "mapping_versions",
                          ["mapping_version_id", "tenant_id"], ["id", "tenant_id"])
    op.create_index("ix_incidents_mapping_version_id", "incidents", ["mapping_version_id"])


def downgrade() -> None:
    op.drop_index("ix_incidents_mapping_version_id", "incidents")
    op.drop_constraint("fk_incidents_mapping_version", "incidents", type_="foreignkey")
    op.drop_column("incidents", "mapping_version_id")
    op.drop_table("mapping_versions")
    op.drop_table("mapping_assets")
    op.drop_table("mapping_files")
    op.execute("DROP FUNCTION mapping_store_unchangeable()")
