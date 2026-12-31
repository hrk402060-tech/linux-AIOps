import os
import subprocess
import sys
from collections.abc import Generator
from datetime import datetime, timezone
from pathlib import Path

import pytest
from sqlalchemy import Engine, MetaData, Table, create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from test_kubernetes_helm_lifecycle_migration import migrate, seed_legacy_helm

OLD = "20261231_60"
NEW = "20261231_61"
ADOPTIONS = "kubernetes_helm_adoptions"
REVISIONS = "kubernetes_helm_revisions"
UID = "10000000-0000-4000-8000-000000000001"


@pytest.fixture
def legacy_db(tmp_path: Path) -> Generator[Engine, None, None]:
    engine = create_engine(f"sqlite:///{tmp_path / 'adoption.db'}")
    try:
        migrate(engine, "upgrade", OLD)
        seed_legacy_helm(engine)
        metadata = MetaData()
        operations = Table("kubernetes_operations", metadata, autoload_with=engine, resolve_fks=False)
        revisions = Table(REVISIONS, metadata, autoload_with=engine, resolve_fks=False)
        with engine.begin() as db:
            original = db.execute(operations.select()).mappings().one()
            db.execute(operations.insert().values({**original, "id": "next", "request_id": "next-request"}))
            for version, operation in enumerate(("legacy", "next"), start=1):
                db.execute(revisions.insert().values(
                    operation_id=operation, previous_id="legacy" if version == 2 else None,
                    cluster_id="fixture", namespace="orders", release="web", release_uid=UID,
                    scope_digest="1" * 64, generation=version, revision=version, repository="chart",
                    repository_uid="10000000-0000-4000-8000-000000000002", chart_digest="sha256:" + "a" * 64,
                    chart_version=f"1.0.{version}", spec_digest="2" * 64,
                    verified_at=datetime(2026, 12, 31, 1, version, tzinfo=timezone.utc),
                ))
        yield engine
    finally:
        engine.dispose()


def history(engine: Engine) -> list[tuple[object, ...]]:
    with engine.connect() as db:
        rows = db.execute(text(
            "SELECT o.*, r.* FROM kubernetes_operations o JOIN kubernetes_helm_revisions r "
            "ON o.id = r.operation_id ORDER BY r.revision"
        ))
        return [tuple(row) for row in rows]


def test_empty_adoption_schema_roundtrip_keeps_existing_revisions(legacy_db: Engine) -> None:
    before = set(inspect(legacy_db).get_table_names())
    records = history(legacy_db)
    assert len(records) == 2
    migrate(legacy_db, "upgrade", NEW)
    schema = inspect(legacy_db)
    assert set(schema.get_table_names()) == before | {ADOPTIONS}
    assert schema.get_pk_constraint(ADOPTIONS)["constrained_columns"] == ["operation_id"]
    assert any(
        fk["constrained_columns"] == ["operation_id"] and fk["referred_table"] == REVISIONS
        and fk["referred_columns"] == ["operation_id"] for fk in schema.get_foreign_keys(ADOPTIONS)
    )
    assert {tuple(item["column_names"]) for item in schema.get_unique_constraints(ADOPTIONS)} == {
        ("cluster_id", "release_uid"),
    }
    assert {c["name"] for c in schema.get_columns(ADOPTIONS) if c["nullable"]} == {"marker"}
    with legacy_db.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM kubernetes_helm_adoptions")) == 0
    assert history(legacy_db) == records
    migrate(legacy_db, "downgrade", OLD)
    assert set(inspect(legacy_db).get_table_names()) == before
    assert history(legacy_db) == records
    with legacy_db.connect() as db:
        assert db.scalar(text("SELECT version_num FROM alembic_version")) == OLD


def test_adopted_release_is_unique_and_survives_blocked_downgrade(legacy_db: Engine) -> None:
    migrate(legacy_db, "upgrade", NEW)
    table = Table(ADOPTIONS, MetaData(), autoload_with=legacy_db, resolve_fks=False)
    row = {
        "cluster_id": "fixture", "release_uid": UID, "namespace_uid": "10000000-0000-4000-8000-000000000003",
        "repository_generation": 1, "repository_spec_digest": "b" * 64, "marker": None,
    }
    with legacy_db.begin() as db:
        db.execute(table.insert().values(**row, operation_id="legacy"))
        saved = db.execute(table.select()).one()
    with pytest.raises(IntegrityError, match="UNIQUE constraint failed"):
        with legacy_db.begin() as db:
            db.execute(table.insert().values(**row, operation_id="next"))
    records = history(legacy_db)
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", OLD],
        cwd=Path(__file__).resolve().parents[1],
        env={**os.environ, "DATABASE_URL": str(legacy_db.url), "PYTHONUTF8": "1"},
        capture_output=True, text=True, encoding="utf-8", timeout=90, check=False,
    )
    assert result.returncode != 0 and "禁止降级" in result.stderr, result.stderr
    assert history(legacy_db) == records
    with legacy_db.connect() as db:
        assert db.scalar(text("SELECT version_num FROM alembic_version")) == NEW
        assert db.execute(table.select()).one() == saved
