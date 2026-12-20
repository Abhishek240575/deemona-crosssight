"""Engineer feedback on analyses and numbered investigation attempts. Additive only; downgrade
drops exactly what this adds. Existing analyses are numbered 1, 2, ... per incident by age.

Revision ID: 0014_analysis_feedback
Revises: 0013_password_reset
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "0014_analysis_feedback"
down_revision = "0013_password_reset"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "analysis_feedback",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("tenant_id", UUID(as_uuid=True), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("analysis_id", UUID(as_uuid=True), sa.ForeignKey("analyses.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("user_email", sa.String(320), nullable=True),
        sa.Column("verdict", sa.String(20), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False, server_default=""),
        sa.Column("tried", sa.Text(), nullable=False, server_default=""),
        sa.Column("reinvestigation_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_analysis_feedback_tenant_id", "analysis_feedback", ["tenant_id"])
    op.create_index("ix_analysis_feedback_incident_id", "analysis_feedback", ["incident_id"])
    op.create_index("ix_analysis_feedback_analysis_id", "analysis_feedback", ["analysis_id"])
    op.add_column("analyses", sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("analyses", sa.Column("feedback_id", UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_analyses_feedback_id", "analyses", "analysis_feedback", ["feedback_id"], ["id"],
                          ondelete="SET NULL")
    op.execute(
        """
        UPDATE analyses a SET attempt = n.rn
        FROM (SELECT id, row_number() OVER (PARTITION BY incident_id ORDER BY created_at, id) AS rn FROM analyses) n
        WHERE a.id = n.id
        """
    )


def downgrade() -> None:
    op.drop_constraint("fk_analyses_feedback_id", "analyses", type_="foreignkey")
    op.drop_column("analyses", "feedback_id")
    op.drop_column("analyses", "attempt")
    op.drop_index("ix_analysis_feedback_analysis_id", table_name="analysis_feedback")
    op.drop_index("ix_analysis_feedback_incident_id", table_name="analysis_feedback")
    op.drop_index("ix_analysis_feedback_tenant_id", table_name="analysis_feedback")
    op.drop_table("analysis_feedback")
