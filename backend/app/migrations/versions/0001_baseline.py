"""Baseline: the core investigator schema as it was before migrations were introduced.

Databases created by the earlier `create_all` start-up already have these tables; for them
this revision changes nothing and is only recorded as applied.

Revision ID: 0001_baseline
Revises:
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    existing = set(sa.inspect(op.get_bind()).get_table_names())

    if "connectors" not in existing:
        op.create_table(
            "connectors",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("name", sa.String(120), nullable=False),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("config", JSONB, nullable=False),
            sa.Column("secret_env", sa.String(120), nullable=False),
            sa.Column("enabled", sa.Boolean, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("name", name="connectors_name_key"),
        )

    if "incidents" not in existing:
        op.create_table(
            "incidents",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("title", sa.String(300), nullable=False),
            sa.Column("platform", sa.String(20), nullable=False),
            sa.Column("source", sa.String(30), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("connector_id", UUID(as_uuid=True), sa.ForeignKey("connectors.id"), nullable=True),
            sa.Column("external_ref", sa.String(200)),
            sa.Column("workflow", sa.String(300)),
            sa.Column("session", sa.String(300)),
            sa.Column("mapping", sa.String(300)),
            sa.Column("folder", sa.String(300)),
            sa.Column("run_id", sa.String(100)),
            sa.Column("occurred_at", sa.String(64)),
            sa.Column("facts", JSONB, nullable=False),
            sa.Column("log_filename", sa.String(300)),
            sa.Column("raw_log", sa.Text, nullable=False),
            sa.Column("log_format", sa.String(40), nullable=False),
            sa.Column("total_lines", sa.Integer, nullable=False),
            sa.Column("primary_evidence_id", sa.String(20)),
            sa.Column("primary_error_code", sa.String(60)),
            sa.Column("primary_error_message", sa.Text),
            sa.Column("external_codes", JSONB, nullable=False),
            sa.Column("preliminary_category", sa.String(60), nullable=False),
            sa.Column("fingerprint", sa.String(40)),
            sa.Column("normalized_error", sa.Text),
            sa.Column("severity", sa.String(20)),
            sa.Column("category", sa.String(60)),
            sa.Column("analysis_error", sa.Text),
            sa.Column("resolution_notes", sa.Text),
            sa.Column("resolved_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_incidents_fingerprint", "incidents", ["fingerprint"])
        op.create_index("ix_incidents_created_at", "incidents", ["created_at"])

    if "log_events" not in existing:
        op.create_table(
            "log_events",
            sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
            sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
            sa.Column("evidence_id", sa.String(20), nullable=False),
            sa.Column("line_start", sa.Integer, nullable=False),
            sa.Column("line_end", sa.Integer, nullable=False),
            sa.Column("severity", sa.String(10), nullable=False),
            sa.Column("code", sa.String(60)),
            sa.Column("timestamp", sa.String(64)),
            sa.Column("thread", sa.String(200)),
            sa.Column("message", sa.Text, nullable=False),
            sa.Column("external_codes", JSONB, nullable=False),
        )
        op.create_index("ix_log_events_incident_id", "log_events", ["incident_id"])
        op.create_index("ix_log_events_incident_evidence", "log_events", ["incident_id", "evidence_id"], unique=True)

    if "analyses" not in existing:
        op.create_table(
            "analyses",
            sa.Column("id", UUID(as_uuid=True), primary_key=True),
            sa.Column("incident_id", UUID(as_uuid=True), sa.ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False),
            sa.Column("status", sa.String(20), nullable=False),
            sa.Column("model", sa.String(60), nullable=False),
            sa.Column("result", JSONB),
            sa.Column("validation_warnings", JSONB, nullable=False),
            sa.Column("error", sa.Text),
            sa.Column("input_tokens", sa.Integer),
            sa.Column("output_tokens", sa.Integer),
            sa.Column("similar_incident_ids", JSONB, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_analyses_incident_id", "analyses", ["incident_id"])

    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_incidents_normalized_error_trgm "
        "ON incidents USING gin (normalized_error gin_trgm_ops)"
    )


def downgrade() -> None:
    for table in ("analyses", "log_events", "incidents", "connectors"):
        op.drop_table(table)
