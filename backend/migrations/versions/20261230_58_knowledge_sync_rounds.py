"""Persist scheduled observations only. Existing source runs have no round ID."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_58"
down_revision = "20261120_57"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "knowledge_sync_rounds",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("last_error_at", sa.DateTime(timezone=True)),
        sa.Column("planned_count", sa.Integer(), nullable=False),
        sa.Column("success_count", sa.Integer(), nullable=False),
        sa.Column("failed_count", sa.Integer(), nullable=False),
        sa.Column("skipped_count", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "planned_count > 0 AND success_count >= 0 AND failed_count >= 0 AND skipped_count >= 0 "
            "AND ((finished_at IS NULL AND success_count + failed_count + skipped_count < planned_count) "
            "OR (finished_at IS NOT NULL AND success_count + failed_count + skipped_count = planned_count))",
            name="ck_knowledge_round_progress",
        ),
    )
    op.create_index("ix_knowledge_round_started", "knowledge_sync_rounds", ["started_at", "id"])


def downgrade() -> None:
    op.drop_table("knowledge_sync_rounds")
