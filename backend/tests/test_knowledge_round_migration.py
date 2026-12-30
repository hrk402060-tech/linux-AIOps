import os
from pathlib import Path
import subprocess
import sys

from sqlalchemy import create_engine, inspect, text


def test_round_migration_does_not_invent_history_or_change_old_rows(tmp_path: Path) -> None:
    root = Path(__file__).resolve().parents[1]
    url = f"sqlite:///{tmp_path / 'rounds.db'}"

    def migrate(*args: str) -> None:
        subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=root, env={**os.environ, "DATABASE_URL": url},
            capture_output=True, text=True, check=True, timeout=60,
        )

    migrate("upgrade", "20261120_57")
    engine = create_engine(url)
    original = set(inspect(engine).get_table_names())
    with engine.begin() as db:
        db.execute(text(
            "INSERT INTO knowledge_sync_runs (id,source_name,mode,status,advisory_count,message,started_at) "
            "VALUES ('old','example','online','running',0,'legacy','2026-12-30 13:59:59')"
        ))
    migrate("upgrade", "20261230_58")
    assert set(inspect(engine).get_table_names()) == original | {"knowledge_sync_rounds"}
    with engine.connect() as db:
        assert db.scalar(text("SELECT count(*) FROM knowledge_sync_rounds")) == 0
    migrate("downgrade", "20261120_57")
    assert set(inspect(engine).get_table_names()) == original
    with engine.connect() as db:
        assert db.execute(text("SELECT id, status FROM knowledge_sync_runs")).all() == [("old", "running")]
    engine.dispose()
