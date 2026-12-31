"""Record verified external Helm baselines without rewriting any earlier releases."""
import sqlalchemy as sa
from alembic import op

revision = "20261231_61"
down_revision = "20261231_60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "kubernetes_helm_adoptions",
        sa.Column("operation_id", sa.String(36),
                  sa.ForeignKey("kubernetes_helm_revisions.operation_id", ondelete="RESTRICT"), primary_key=True),
        sa.Column("cluster_id", sa.String(36), nullable=False),
        sa.Column("release_uid", sa.String(36), nullable=False),
        sa.Column("namespace_uid", sa.String(36), nullable=False),
        sa.Column("repository_generation", sa.BigInteger(), nullable=False),
        sa.Column("repository_spec_digest", sa.String(64), nullable=False),
        sa.Column("marker", sa.String(36)),
        sa.UniqueConstraint("cluster_id", "release_uid", name="uq_helm_adoption_object"),
        sa.CheckConstraint("repository_generation > 0", name="ck_helm_adoption_generation"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT 1 FROM kubernetes_helm_adoptions LIMIT 1")):
        raise RuntimeError("已有纳管基线，禁止降级删除核验证据")
    op.drop_table("kubernetes_helm_adoptions")
