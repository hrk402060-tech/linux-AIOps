from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.database import Base


class KubernetesOperation(Base):
    __tablename__ = "kubernetes_operations"
    __table_args__ = (
        Index("ix_kubernetes_operations_cluster_created", "cluster_id", "created_at", "id"),
        UniqueConstraint("cluster_id", "requester_id", "request_id", name="uq_kubernetes_operation_submission"),
        UniqueConstraint("active_cluster_id", name="uq_kubernetes_operation_active"),
        CheckConstraint(
            "(status IN ('running','unknown') AND active_cluster_id IS NOT NULL AND active_cluster_id = cluster_id)"
            " OR (status NOT IN ('running','unknown') AND active_cluster_id IS NULL)",
            name="ck_kubernetes_operation_active",
        ),
        CheckConstraint("requester_id <> reviewer_id", name="ck_kubernetes_operation_review"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    cluster_id: Mapped[str] = mapped_column(ForeignKey("kubernetes_clusters.id", ondelete="RESTRICT"))
    active_cluster_id: Mapped[str | None] = mapped_column(String(36))
    request_id: Mapped[str] = mapped_column(String(36))
    cluster_revision: Mapped[int]
    credential_revision: Mapped[int]
    policy_digest: Mapped[str] = mapped_column(String(64))
    profile_id: Mapped[str] = mapped_column(String(128))
    profile_digest: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(Text)
    summary: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(16))
    requester_id: Mapped[str] = mapped_column(String(36))
    requester_revision: Mapped[int]
    requested_by: Mapped[str] = mapped_column(String(64))
    reviewer_id: Mapped[str | None] = mapped_column(String(36))
    reviewer_revision: Mapped[int | None]
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    review_reason: Mapped[str | None] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(Text)
    version: Mapped[int] = mapped_column(default=1)
    __mapper_args__ = {"version_id_col": version}
