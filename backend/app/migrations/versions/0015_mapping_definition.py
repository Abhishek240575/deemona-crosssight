"""Mapping definition (parsed PowerCenter export) attached to an incident. Additive only.

Revision ID: 0015_mapping_definition
Revises: 0014_analysis_feedback
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0015_mapping_definition"
down_revision = "0014_analysis_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incidents", sa.Column("mapping_definition", JSONB(), nullable=True))
    op.add_column("incidents", sa.Column("mapping_definition_filename", sa.String(300), nullable=True))


def downgrade() -> None:
    op.drop_column("incidents", "mapping_definition_filename")
    op.drop_column("incidents", "mapping_definition")
