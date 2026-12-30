"""Persist two-person approvals and serialize active cluster operations."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_59"
down_revision = "20261230_58"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kubernetes_operations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("cluster_id", sa.String(36), sa.ForeignKey("kubernetes_clusters.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("active_cluster_id", sa.String(36)),
        sa.Column("request_id", sa.String(36), nullable=False),
        sa.Column("cluster_revision", sa.Integer(), nullable=False),
        sa.Column("credential_revision", sa.Integer(), nullable=False),
        sa.Column("policy_digest", sa.String(64), nullable=False),
        sa.Column("profile_id", sa.String(128), nullable=False),
        sa.Column("profile_digest", sa.String(128), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("reason", sa.String(300), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("requester_id", sa.String(36), nullable=False),
        sa.Column("requester_revision", sa.Integer(), nullable=False),
        sa.Column("requested_by", sa.String(64), nullable=False),
        sa.Column("reviewer_id", sa.String(36)),
        sa.Column("reviewer_revision", sa.Integer()),
        sa.Column("reviewed_by", sa.String(64)),
        sa.Column("review_reason", sa.String(300)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("result", sa.Text()),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("cluster_id", "requester_id", "request_id", name="uq_kubernetes_operation_submission"),
        sa.UniqueConstraint("active_cluster_id", name="uq_kubernetes_operation_active"),
        sa.CheckConstraint(
            "(status IN ('running','unknown') AND active_cluster_id IS NOT NULL AND active_cluster_id = cluster_id)"
            " OR (status NOT IN ('running','unknown') AND active_cluster_id IS NULL)",
            name="ck_kubernetes_operation_active",
        ),
        sa.CheckConstraint("requester_id <> reviewer_id", name="ck_kubernetes_operation_review"),
    )
    op.create_index("ix_kubernetes_operations_cluster_created", "kubernetes_operations", ["cluster_id", "created_at", "id"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM kubernetes_operations LIMIT 1")):
        raise RuntimeError("已有集群变更记录，禁止降级删除审批和执行历史")
    op.drop_table("kubernetes_operations")
