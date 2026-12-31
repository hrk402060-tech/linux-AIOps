"""Record Flux acknowledgements separately from verified Helm revisions."""
import sqlalchemy as sa
from alembic import op

revision = "20261231_60"
down_revision = "20261230_59"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kubernetes_helm_revisions",
        sa.Column("operation_id", sa.String(36), sa.ForeignKey("kubernetes_operations.id", ondelete="RESTRICT"),
                  primary_key=True),
        sa.Column("previous_id", sa.String(36),
                  sa.ForeignKey("kubernetes_helm_revisions.operation_id", ondelete="RESTRICT")),
        sa.Column("cluster_id", sa.String(36), nullable=False),
        sa.Column("scope_digest", sa.String(64), nullable=False),
        sa.Column("namespace", sa.String(63), nullable=False),
        sa.Column("release", sa.String(53), nullable=False),
        sa.Column("release_uid", sa.String(36), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("revision", sa.BigInteger(), nullable=False),
        sa.Column("repository", sa.String(63), nullable=False),
        sa.Column("repository_uid", sa.String(36), nullable=False),
        sa.Column("chart_digest", sa.String(71), nullable=False),
        sa.Column("chart_version", sa.String(64), nullable=False),
        sa.Column("spec_digest", sa.String(64), nullable=False),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("generation > 0 AND revision > 0", name="ck_helm_revision_positive"),
    )
    op.create_index("ix_helm_revision_chain", "kubernetes_helm_revisions",
                    ["cluster_id", "release_uid", "revision"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM kubernetes_helm_revisions LIMIT 1")):
        raise RuntimeError("已有 Helm 回执，禁止降级删除发布证据")
    op.drop_table("kubernetes_helm_revisions")
