"""Enterprise foundation: tenants, users and roles, audit log, tenant-scoped data and
encrypted connector credentials.

Additive: existing incidents and connectors are assigned to a tenant named "Default", so no
data is lost or hidden. Reversible: `alembic downgrade 0001_baseline` removes everything this
revision added. A downgrade drops tenants, users, the audit log and encrypted connector
passwords (connectors that used one get an empty `secret_env` and must be re-configured), and
fails if two tenants have a connector with the same name.

Revision ID: 0002_enterprise_foundation
Revises: 0001_baseline
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0002_enterprise_foundation"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

DEFAULT_TENANT_ID = "00000000-0000-0000-0000-000000000001"


def upgrade() -> None:
    op.create_table(
        "tenants",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("slug", sa.String(63), nullable=False, unique=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute(
        f"INSERT INTO tenants (id, name, slug, is_active, created_at) "
        f"VALUES ('{DEFAULT_TENANT_ID}', 'Default', 'default', true, now())"
    )

    op.create_table(
        "users",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("email", sa.String(320), nullable=False, unique=True),
        sa.Column("full_name", sa.String(200), nullable=False, server_default=""),
        sa.Column("role", sa.String(40), nullable=False),
        sa.Column("password_hash", sa.String(300)),
        sa.Column("oidc_subject", sa.String(500), unique=True),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("token_version", sa.Integer, nullable=False, server_default="0"),
        sa.Column("failed_login_count", sa.Integer, nullable=False, server_default="0"),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "role IN ('super_admin','tenant_admin','data_engineering_analyst',"
            "'etl_operations_operator','read_only_auditor')",
            name="ck_users_role",
        ),
    )
    op.create_index("ix_users_tenant_id", "users", ["tenant_id"])

    op.create_table(
        "audit_logs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id")),
        sa.Column("actor_user_id", UUID(as_uuid=True)),
        sa.Column("actor_email", sa.String(320)),
        sa.Column("action", sa.String(80), nullable=False),
        sa.Column("outcome", sa.String(20), nullable=False, server_default="success"),
        sa.Column("target_type", sa.String(40)),
        sa.Column("target_id", sa.String(100)),
        sa.Column("details", JSONB, nullable=False, server_default="{}"),
        sa.Column("ip", sa.String(64)),
        sa.Column("user_agent", sa.String(400)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_audit_logs_tenant_created", "audit_logs", ["tenant_id", "created_at"])
    # Append-only: the application can insert audit rows but never change or delete them.
    op.execute(
        """
        CREATE FUNCTION audit_logs_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs is append-only';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        "CREATE TRIGGER audit_logs_no_update_delete BEFORE UPDATE OR DELETE ON audit_logs "
        "FOR EACH ROW EXECUTE FUNCTION audit_logs_append_only()"
    )

    # Tenant ownership of existing data.
    for table in ("connectors", "incidents"):
        op.add_column(table, sa.Column("tenant_id", UUID(as_uuid=True), nullable=True))
        op.execute(f"UPDATE {table} SET tenant_id = '{DEFAULT_TENANT_ID}'")
        op.alter_column(table, "tenant_id", nullable=False)
        op.create_foreign_key(f"fk_{table}_tenant_id", table, "tenants", ["tenant_id"], ["id"])
        op.create_index(f"ix_{table}_tenant_id", table, ["tenant_id"])

    op.add_column(
        "incidents",
        sa.Column("created_by_user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL", name="fk_incidents_created_by"), nullable=True),
    )

    # Connector names are unique per tenant, not globally; credentials may be stored encrypted.
    op.drop_constraint("connectors_name_key", "connectors", type_="unique")
    op.create_unique_constraint("uq_connectors_tenant_name", "connectors", ["tenant_id", "name"])
    op.alter_column("connectors", "secret_env", existing_type=sa.String(120), nullable=True)
    op.add_column("connectors", sa.Column("secret_ciphertext", sa.Text, nullable=True))


def downgrade() -> None:
    op.drop_column("connectors", "secret_ciphertext")
    op.execute("UPDATE connectors SET secret_env = '' WHERE secret_env IS NULL")
    op.alter_column("connectors", "secret_env", existing_type=sa.String(120), nullable=False)
    op.drop_constraint("uq_connectors_tenant_name", "connectors", type_="unique")
    op.create_unique_constraint("connectors_name_key", "connectors", ["name"])

    op.drop_column("incidents", "created_by_user_id")
    for table in ("incidents", "connectors"):
        op.drop_index(f"ix_{table}_tenant_id", table_name=table)
        op.drop_constraint(f"fk_{table}_tenant_id", table, type_="foreignkey")
        op.drop_column(table, "tenant_id")

    op.execute("DROP TRIGGER IF EXISTS audit_logs_no_update_delete ON audit_logs")
    op.execute("DROP FUNCTION IF EXISTS audit_logs_append_only()")
    op.drop_table("audit_logs")
    op.drop_table("users")
    op.drop_table("tenants")
