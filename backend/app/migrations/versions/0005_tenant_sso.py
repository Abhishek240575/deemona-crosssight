"""Per-tenant single sign-on (Okta, Microsoft Entra ID or any OpenID Connect provider).
Additive only; downgrade drops the table.

Revision ID: 0005_tenant_sso
Revises: 0004_sla_business_impact
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0005_tenant_sso"
down_revision = "0004_sla_business_impact"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_sso",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False, unique=True),
        sa.Column("provider", sa.String(20), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False, server_default="Single sign-on"),
        sa.Column("issuer", sa.String(500), nullable=False),
        sa.Column("client_id", sa.String(300), nullable=False),
        sa.Column("client_secret_ciphertext", sa.Text, nullable=False),
        sa.Column("scopes", sa.String(300), nullable=False, server_default="openid email profile"),
        sa.Column("email_domains", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("groups_claim", sa.String(100), nullable=False, server_default="groups"),
        sa.Column("role_mapping", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("auto_provision", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("sso_only", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("tenant_sso")
