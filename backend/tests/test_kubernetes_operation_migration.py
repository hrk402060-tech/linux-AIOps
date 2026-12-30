import os
import subprocess
import sys
from pathlib import Path

from sqlalchemy import create_engine, inspect


def test_operation_schema_roundtrip(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'operation.db'}"

    def run(command: str, revision: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", command, revision],
            cwd=root, env={**os.environ, "DATABASE_URL": url},
            check=True, capture_output=True, text=True, timeout=90,
        )

    engine = create_engine(url)
    try:
        run("upgrade", "20261230_58")
        before = set(inspect(engine).get_table_names())
        run("upgrade", "20261230_59")
        inspection = inspect(engine)
        assert set(inspection.get_table_names()) - before == {"kubernetes_operations"}
        constraints = inspection.get_unique_constraints("kubernetes_operations")
        assert {tuple(row["column_names"]) for row in constraints} >= {
            ("cluster_id", "requester_id", "request_id"), ("active_cluster_id",),
        }
        run("downgrade", "20261230_58")
        assert set(inspect(engine).get_table_names()) == before
    finally:
        engine.dispose()
