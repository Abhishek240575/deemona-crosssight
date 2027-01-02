"""Searchable copy of what each stored mapping version contains. Additive only.

Every row here is derived from the stored original and can be rebuilt, so unlike files and versions
these tables may change (a newer reader replaces the rows).

Revision ID: 0019_mapping_model
Revises: 0018_mapping_store
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0019_mapping_model"
down_revision = "0018_mapping_store"
branch_labels = None
depends_on = None


def _child(name: str, *columns: sa.Column) -> None:
    op.create_table(
        name,
        sa.Column("id", sa.BigInteger, sa.Identity(), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("version_id", UUID(as_uuid=True), nullable=False),
        *columns,
        sa.ForeignKeyConstraint(["version_id", "tenant_id"], ["mapping_versions.id", "mapping_versions.tenant_id"], name=f"fk_{name}_version"),
    )
    op.create_index(f"ix_{name}_version_id", name, ["version_id"])


def upgrade() -> None:
    op.create_table(
        "mapping_analyses",
        sa.Column("version_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("reader_version", sa.Integer, nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("error", sa.Text),
        sa.Column("settings", JSONB(), nullable=False, server_default="{}"),
        sa.Column("not_modelled", JSONB(), nullable=False, server_default="{}"),
        sa.Column("findings", JSONB(), nullable=False, server_default="[]"),
        sa.Column("analysed_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["version_id", "tenant_id"], ["mapping_versions.id", "mapping_versions.tenant_id"], name="fk_mapping_analyses_version"),
        sa.CheckConstraint("status IN ('ready','failed')", name="ck_mapping_analyses_status"),
    )
    _child("mapping_transformations", sa.Column("name", sa.Text, nullable=False), sa.Column("kind", sa.String(30), nullable=False),
           sa.Column("native_type", sa.Text, nullable=False), sa.Column("definition", sa.Text, nullable=False),
           sa.Column("defined", sa.Boolean, nullable=False), sa.Column("groups", JSONB(), nullable=False), sa.Column("rules", JSONB(), nullable=False),
           sa.Column("properties", JSONB(), nullable=False), sa.Column("line", sa.Integer, nullable=False))
    _child("mapping_ports",
           sa.Column("transformation_id", sa.BigInteger, sa.ForeignKey("mapping_transformations.id", ondelete="CASCADE"), nullable=False),
           sa.Column("name", sa.Text, nullable=False), sa.Column("is_input", sa.Boolean, nullable=False), sa.Column("is_output", sa.Boolean, nullable=False),
           sa.Column("is_variable", sa.Boolean, nullable=False), sa.Column("datatype", sa.Text, nullable=False),
           sa.Column("precision", sa.BigInteger, nullable=False), sa.Column("scale", sa.BigInteger, nullable=False),
           sa.Column("nullable", sa.Boolean, nullable=False), sa.Column("default", sa.Text, nullable=False), sa.Column("expression", sa.Text, nullable=False),
           sa.Column("group", sa.Text, nullable=False), sa.Column("role", sa.Text, nullable=False), sa.Column("fed_by", JSONB(), nullable=False),
           sa.Column("line", sa.Integer, nullable=False))
    op.create_index("ix_mapping_ports_transformation_id", "mapping_ports", ["transformation_id"])
    # By name, not by key: a broken link points at something that does not exist, and must be kept.
    _child("mapping_links", sa.Column("from_transformation", sa.Text, nullable=False), sa.Column("from_port", sa.Text, nullable=False),
           sa.Column("to_transformation", sa.Text, nullable=False), sa.Column("to_port", sa.Text, nullable=False), sa.Column("line", sa.Integer, nullable=False))
    _child("mapping_parameters", sa.Column("name", sa.Text, nullable=False), sa.Column("kind", sa.String(20), nullable=False),
           sa.Column("declared", sa.Boolean, nullable=False), sa.Column("datatype", sa.Text, nullable=False),
           sa.Column("has_default", sa.Boolean, nullable=False), sa.Column("used_in", JSONB(), nullable=False))
    _child("mapping_dependencies", sa.Column("kind", sa.String(30), nullable=False), sa.Column("name", sa.Text, nullable=False),
           sa.Column("via", sa.Text, nullable=False))
    op.execute("CREATE INDEX ix_mapping_dependencies_name ON mapping_dependencies (tenant_id, kind, md5(lower(name)))")


def downgrade() -> None:
    for t in ("mapping_dependencies", "mapping_parameters", "mapping_links", "mapping_ports", "mapping_transformations", "mapping_analyses"):
        op.drop_table(t)
