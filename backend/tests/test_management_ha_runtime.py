"""Opt-in smoke test of a locally built release, with a private, disposable PostgreSQL."""
import base64
from contextlib import ExitStack
import os
import re
import secrets
import subprocess
import time

import pytest

RELEASE = os.environ.get("MANAGEMENT_HA_TEST_RELEASE", "")
pytestmark = pytest.mark.skipif(not RELEASE, reason="requires locally built Linux HA images")


def docker(*args: str, env: dict[str, str] | None = None, data: bytes | None = None, fails: bool = False) -> str:
    result = subprocess.run(["docker", *args], input=data, env={**os.environ, **(env or {})},
                            capture_output=True, timeout=60)
    if (result.returncode != 0) != fails:
        raise RuntimeError(f"Docker {args[0]} returned {result.returncode}")
    return result.stdout.decode().strip()


def wait_for(*args: str) -> None:
    deadline = time.monotonic() + 40
    while True:
        try:
            docker(*args)
            return
        except RuntimeError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)


def create_db(cleanup: ExitStack, network: str, secret: str) -> str:
    db = docker("run", "--rm", "--pull", "never", "-d", "--network", network, "--network-alias", "management-db-rw",
                "--tmpfs", "/var/lib/postgresql/data:rw", "-e", "POSTGRES_PASSWORD",
                "local/management-base:db-" + RELEASE, env={"POSTGRES_PASSWORD": secrets.token_hex(32)})
    cleanup.callback(docker, "stop", "--timeout", "5", db)
    wait_for("exec", db, "pg_isready", "-U", "postgres", "-h", "127.0.0.1")
    schema = f"CREATE ROLE manager LOGIN PASSWORD '{secret}';\nCREATE DATABASE management OWNER manager;\n"
    docker("exec", "-i", db, "psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", data=schema.encode())
    return db


def test_initialization_and_gateway() -> None:
    assert re.fullmatch("[a-f0-9]{16}", RELEASE)
    name = "mgmt-smoke-" + secrets.token_hex(8)
    images = {role: "local/management-ha:" + role + "-" + RELEASE for role in ("api", "web", "init")}
    with ExitStack() as cleanup:
        docker("network", "create", "--internal", name)
        cleanup.callback(docker, "network", "rm", name)
        password = secrets.token_hex(32)
        db = create_db(cleanup, name, password)
        args = ["run", "--rm", "--pull", "never", "--network", name, "--read-only", "--cap-drop", "ALL",
                "--security-opt", "no-new-privileges", "--tmpfs", "/tmp:rw,mode=0700,uid=10001,gid=10001"]
        pg = {"PGHOST": "management-db-rw", "PGDATABASE": "management", "PGUSER": "manager",
              "PGPASSWORD": password, "PGTARGETSESSIONATTRS": "read-write", "PGCONNECT_TIMEOUT": "5",
              "DATABASE_URL": "postgresql+psycopg:///management"}
        envs = [arg for key in pg for arg in ("-e", key)]
        opts = [*args, *envs, "--tmpfs", "/var/lib/linux-ops:rw,mode=0700,uid=10001,gid=10001"]
        run = [*opts, "--entrypoint", "python", images["api"], "-B", "/opt/management_ha_bootstrap.py"]
        assert "preflight" in docker(*run, "preflight", env=pg)
        docker(*args, *envs, images["init"], env=pg)
        docker(*run, "preflight", env=pg, fails=True)
        setup = {**pg, "AUTH_BOOTSTRAP_USERNAME": "admin", "AUTH_BOOTSTRAP_PASSWORD": secrets.token_hex(16) + "A1!"}
        first = [*opts, "-e", "AUTH_BOOTSTRAP_USERNAME", "-e", "AUTH_BOOTSTRAP_PASSWORD",
                 "--entrypoint", "python", images["api"], "-B", "/opt/management_ha_bootstrap.py", "bootstrap"]
        assert "bootstrap" in docker(*first, env=setup)
        docker(*first, env=setup, fails=True)
        assert docker("exec", db, "psql", "-XAt", "-U", "postgres", "-d", "management", "-c",
                      "SELECT version_num,(SELECT count(*) FROM pg_stat_user_tables),"
                      "(SELECT count(*) FROM users WHERE must_change_password) FROM alembic_version") == "20261231_61|84|1"
        key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        api = docker(*opts, "--network-alias", "management-api", "-e", "CREDENTIAL_MASTER_KEY", "-d",
                     images["api"], env={**pg, "CREDENTIAL_MASTER_KEY": key})
        cleanup.callback(docker, "stop", "--timeout", "5", api)
        web = docker(*args, "-d", images["web"])
        cleanup.callback(docker, "stop", "--timeout", "5", web)
        fetch = ["exec", web, "wget", "-qO-", "-T", "3"]
        wait_for(*fetch, "http://127.0.0.1:8080/api/health")
        assert "/assets/" in docker(*fetch, "http://127.0.0.1:8080/")
