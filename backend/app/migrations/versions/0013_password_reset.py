"""Forgot password: reset links (stored as SHA-256 hashes only). Additive only; downgrade drops
exactly what this adds.

Revision ID: 0013_password_reset
Revises: 0012_self_registration
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0013_password_reset"
down_revision = "0012_self_registration"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ip", sa.String(64), nullable=True),
    )
    op.create_index("ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"])
    # Per-e-mail rate limits count recent audit entries by action and e-mail.
    op.create_index("ix_audit_logs_action_email_created", "audit_logs", ["action", "actor_email", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_action_email_created", table_name="audit_logs")
    op.drop_index("ix_password_reset_tokens_user_id", table_name="password_reset_tokens")
    op.drop_table("password_reset_tokens")
