"""Opt-in local Linux integration. Requires a cached platform backend image and postgres:16-alpine."""
from contextlib import contextmanager
from collections.abc import Iterator
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
from typing import BinaryIO
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_legacy as legacy  # noqa: E402
import platform_legacy_archive as archive  # noqa: E402
import platform_network as network  # noqa: E402
import platform_site as site  # noqa: E402
import platform_setup as setup  # noqa: E402
import postgres_restore_drill as drill  # noqa: E402
from platform_layout import backend_networks  # noqa: E402

IMAGE = os.environ.get("OPS_TEST_LIFECYCLE_IMAGE", "")
pytestmark = pytest.mark.skipif(not IMAGE, reason="set OPS_TEST_LIFECYCLE_IMAGE to a local backend image")


def compose(cfg: dict, *args: str) -> None:
    result = subprocess.run(["docker", "compose", "-p", cfg["name"], "-f", "-", *args],
                            input=json.dumps(cfg).encode(), capture_output=True, timeout=120)
    if result.returncode:
        raise RuntimeError(f"compose {args[0]} failed ({result.returncode})")


@contextmanager
def disposable() -> Iterator[tuple[dict, dict]]:
    setup.check_local()
    project = "ops" + secrets.token_hex(10)
    password = secrets.token_hex(24)
    state = {"project": project, "mode": "single", "phase": "ready"}
    pg = {"image": "postgres:16-alpine", "networks": ["private"], "tmpfs": ["/var/lib/postgresql/data"],
          "environment": {"POSTGRES_PASSWORD": password, "POSTGRES_USER": "sentinel", "POSTGRES_DB": "sentinel"},
          "healthcheck": {"test": ["CMD", "pg_isready", "-h", "127.0.0.1", "-U", "sentinel"], "interval": "1s",
                          "timeout": "3s", "retries": 30}}
    client = {"image": IMAGE, "entrypoint": ["python", "-c", "import time; time.sleep(600)"]}
    api = {**client, "networks": ["private"], "environment": {
        "DATABASE_URL": f"postgresql+psycopg://sentinel:{password}@postgres:5432/sentinel"}}
    cfg = {"name": project, "networks": {"private": {"internal": True}, "web": {}},
           "services": {"postgres": pg, "backend": api, "frontend": {**client, "networks": ["private", "web"]}}}
    assert not site.containers(state)
    try:
        compose(cfg, "up", "-d", "--pull", "never", "--wait")
        yield state, cfg
    finally:
        compose(cfg, "down", "--timeout", "3")
        assert not site.containers(state)


def seed(cid: str) -> None:
    setup.docker("exec", cid, *legacy.PSQL, "-c", """
        CREATE TABLE public.alembic_version(version_num text);
        INSERT INTO public.alembic_version VALUES ('20261231_61');
        CREATE TABLE public.users(id int);
        CREATE TABLE public.platform_data_jobs(id int);
        CREATE TABLE public.kubernetes_operations(id int);
        DO $$ BEGIN FOR i IN 1..80 LOOP
          EXECUTE format('CREATE TABLE public.%I(id int)', 'example_' || i);
        END LOOP; END $$;""")


def test_network_and_pg_snapshot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with disposable() as (state, cfg):
        ids = site.containers(state)
        pg = ids["postgres"]
        seed(pg)
        for target in ("isolated", "egress", "isolated"):
            cfg["services"]["backend"]["networks"] = backend_networks(target)
            state["backend_network"] = target
            compose(cfg, "up", "-d", "--no-build", "--pull", "never", "--wait", "--no-deps", "frontend", "backend")
            ids = site.containers(state)
            assert ids["postgres"] == pg
            network.verify_runtime(state, cfg, ids)
            monkeypatch.setattr(site, "running", Mock(return_value=ids))
            assert network.inspect(tmp_path, state, cfg)["default_route"] == (target == "egress")
            assert legacy.identity(ids).startswith("16|20261231_61|84|")

        original = archive.docker

        def write_between(*args: str, query: str | None = None, dest: BinaryIO | None = None, timeout: int) -> str:
            if dest:
                setup.docker("exec", pg, *legacy.PSQL, "-c", "INSERT INTO public.users VALUES (1);")
            return original(*args, query=query, dest=dest, timeout=timeout)

        monkeypatch.setattr(archive, "docker", write_between)
        report = archive.collect(pg, tmp_path)
        assert setup.docker("exec", pg, *legacy.PSQL, "-c", "SELECT count(*) FROM public.users;") == "1"
        counts = drill.parse_inventory((tmp_path / "counts.txt").read_text())
        assert counts["users"] == 0
        restored = drill.restore(tmp_path / "management.dump", report["archive_sha256"], counts, "postgres:16-alpine")
        assert restored == {"revision": "20261231_61", "rows": 1, "tables": 84}
