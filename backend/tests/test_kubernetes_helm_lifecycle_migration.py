import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, MetaData, Table, create_engine, inspect, text

OLD = "20261230_59"
NEW = "20261231_60"
REVISIONS = "kubernetes_helm_revisions"


def migrate(engine: Engine, command: str, target: str, *, protected: bool = False) -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", command, target],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": str(engine.url), "PYTHONUTF8": "1"},
        capture_output=True, text=True, encoding="utf-8", timeout=90, check=False,
    )
    if protected:
        assert result.returncode != 0 and "已有 Helm 回执" in result.stderr, result.stderr
    else:
        assert result.returncode == 0, result.stderr


def seed_legacy_helm(engine: Engine) -> None:
    stamp = datetime(2026, 12, 30, 13, 0, tzinfo=timezone.utc)
    metadata = MetaData()
    cluster = Table("kubernetes_clusters", metadata, autoload_with=engine, resolve_fks=False)
    operation = Table("kubernetes_operations", metadata, autoload_with=engine, resolve_fks=False)
    with engine.begin() as db:
        db.execute(cluster.insert().values(
            id="fixture", name="fixture", endpoint="https://192.0.2.10:6443", context="offline",
            created_at=stamp, updated_at=stamp,
        ))
        db.execute(operation.insert().values(
            id="legacy", cluster_id="fixture", request_id="legacy-request", cluster_revision=1,
            credential_revision=1, policy_digest="a" * 64, profile_digest="b" * 64, profile_id="old",
            action="helm", label="legacy", summary="install", reason="initial install", status="succeeded",
            requester_id="author", requester_revision=1, requested_by="author",
            reviewer_id="reviewer", reviewer_revision=1, reviewed_by="reviewer",
            created_at=stamp, updated_at=stamp, expires_at=stamp + timedelta(minutes=30),
            result="release deployed, revision 1", version=4,
        ))


def test_legacy_success_is_not_ownership_and_survives_roundtrip(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'lifecycle.db'}")
    try:
        migrate(engine, "upgrade", OLD)
        seed_legacy_helm(engine)
        before = set(inspect(engine).get_table_names())
        migrate(engine, "upgrade", NEW)
        schema = inspect(engine)
        assert set(schema.get_table_names()) == before | {REVISIONS}
        assert schema.get_pk_constraint(REVISIONS)["constrained_columns"] == ["operation_id"]
        assert {tuple(idx["column_names"]) for idx in schema.get_indexes(REVISIONS)} >= {
            ("cluster_id", "release_uid", "revision"),
        }
        assert {(fk["constrained_columns"][0], fk["referred_table"], fk["referred_columns"][0])
                for fk in schema.get_foreign_keys(REVISIONS)} >= {
            ("operation_id", "kubernetes_operations", "id"),
            ("previous_id", REVISIONS, "operation_id"),
        }
        nullable = {item["name"] for item in schema.get_columns(REVISIONS) if item["nullable"]}
        assert {"verified_at", "previous_id"} <= nullable
        with engine.connect() as db:
            assert db.scalar(text("SELECT count(*) FROM kubernetes_helm_revisions")) == 0
        migrate(engine, "downgrade", OLD)
        assert set(inspect(engine).get_table_names()) == before
        with engine.connect() as db:
            assert db.scalar(text("SELECT version_num FROM alembic_version")) == OLD
            assert db.execute(text("SELECT id, status, result FROM kubernetes_operations")).all() == [
                ("legacy", "succeeded", "release deployed, revision 1"),
            ]
    finally:
        engine.dispose()


@pytest.mark.parametrize("verified", [False, True])
def test_downgrade_preserves_unconfirmed_and_verified_receipts(tmp_path: Path, verified: bool) -> None:
    engine = create_engine(f"sqlite:///{tmp_path / 'receipt.db'}")
    try:
        migrate(engine, "upgrade", NEW)
        seed_legacy_helm(engine)
        revision = Table(REVISIONS, MetaData(), autoload_with=engine, resolve_fks=False)
        with engine.begin() as db:
            if not verified:
                db.execute(text("UPDATE kubernetes_operations SET status='running', active_cluster_id=cluster_id"))
            db.execute(revision.insert().values(
                operation_id="legacy", previous_id=None, cluster_id="fixture", namespace="orders", release="web",
                scope_digest="1" * 64, release_uid="10000000-0000-4000-8000-000000000001",
                generation=1, revision=1, repository="chart", repository_uid="10000000-0000-4000-8000-000000000002",
                chart_digest="sha256:" + "a" * 64, chart_version="1.0.0", spec_digest="2" * 64,
                verified_at=datetime.now(timezone.utc) if verified else None,
            ))
            before = db.execute(revision.select()).one()
        migrate(engine, "downgrade", OLD, protected=True)
        with engine.connect() as db:
            assert db.scalar(text("SELECT version_num FROM alembic_version")) == NEW
            assert db.execute(revision.select()).one() == before
    finally:
        engine.dispose()
