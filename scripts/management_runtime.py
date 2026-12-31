"""Private Docker runtime used by the standalone management installer."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

LABEL = "io.workposition.install"
ROLE = "io.workposition.role"
State = dict[str, Any]


def docker(*args: str, data: bytes | None = None, timeout: int = 60,
           env: dict[str, str] | None = None) -> str:
    proc = subprocess.run(["docker", *args], input=data, capture_output=True,
                          timeout=timeout, env={**os.environ, **(env or {})})
    if proc.returncode:
        # Database and application errors can contain input values.
        raise RuntimeError(f"docker {args[0]} failed, exit={proc.returncode}")
    return proc.stdout.decode().strip()


def labels(state: State, role: str) -> list[str]:
    return ["--label", f"{LABEL}={state['id']}", "--label", f"{ROLE}={role}"]


def prefix(state: State) -> str:
    if not re.fullmatch("[0-9a-f]{32}", state["id"]):
        raise ValueError("invalid installation ID")
    return "mgmt-" + state["id"][:16]


def verify_container(state: State, cid: str, role: str) -> None:
    if not re.fullmatch("[0-9a-f]{64}", cid):
        raise ValueError("expected an immutable container ID")
    attrs = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", cid))
    if attrs.get(LABEL) != state["id"] or attrs.get(ROLE) != role:
        raise ValueError("wrong container ownership")


def wait_pg(cid: str) -> None:
    for _ in range(100):
        try:
            ready = docker("exec", cid, "psql", "-XqAt", "-U", "postgres", "-d", "postgres",
                           "-c", "SELECT 1 WHERE pg_is_in_recovery() IS FALSE;")
            if ready == "1" and docker("exec", cid, "cat", "/proc/1/comm") == "postgres":
                return
        except RuntimeError:
            if docker("inspect", "--format", "{{.State.Running}}", cid) != "true":
                raise
        time.sleep(0.5)
    raise RuntimeError("PostgreSQL did not start")


def provision_db(state: State, slot: str, secret: dict[str, str], initial: bytes | None) -> str:
    name = f"{prefix(state)}-db-{slot}"
    if docker("volume", "ls", "-q", "--filter", "name=^" + name + "$"):
        raise ValueError("database volume already present")
    docker("volume", "create", *labels(state, "database"), name)
    cid = docker("run", "--detach", "--pull", "never", "--name", name, *labels(state, "database"),
                 "--network", prefix(state), "--restart", "unless-stopped",
                 "--mount", f"type=volume,source={name},target=/var/lib/postgresql/data",
                 "-e", "POSTGRES_PASSWORD", state["images"]["db"],
                 env={"POSTGRES_PASSWORD": secrets.token_hex(36)})
    verify_container(state, cid, "database")
    wait_pg(cid)
    pwd = secret["db"]
    if not re.fullmatch("[a-f0-9]{64}", pwd):
        raise ValueError("invalid database configuration")
    sql = f"CREATE ROLE manager LOGIN PASSWORD '{pwd}';\nCREATE DATABASE management OWNER manager;\n"
    docker("exec", "-i", cid, "psql", "-Xq", "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", "postgres",
           data=sql.encode())
    if initial is not None:
        docker("exec", "-i", cid, "pg_restore", "--single-transaction", "--exit-on-error", "--no-owner",
               "--no-acl", "-U", "postgres", "--role=manager", "-d", "management", data=initial, timeout=120)
    return cid


def mount(path: Path, target: str) -> list[str]:
    return ["--mount", f"type=bind,src={path},dst={target},readonly"]


def app_args(home: Path, state: State, slot: str, secret: dict[str, str]) -> tuple[list[str], dict[str, str]]:
    root = prefix(state)
    db = f"{root}-db-{slot}"
    env = {
        "DATABASE_URL": f"postgresql+psycopg://manager:{secret['db']}@{db}:5432/management",
        "CREDENTIAL_MASTER_KEY": secret["master"], "AUTH_COOKIE_NAME": "mgmt_" + state["id"][:16],
        "ALLOWED_ORIGINS": state["origin"], "AUTH_COOKIE_SECURE": str(state["origin"].startswith("https:")).lower(),
        "PYTHONPATH": "/app:/sdk", "HOME": "/tmp", "PYTHONDONTWRITEBYTECODE": "1",
    }
    args = ["--pull", "never", "--network", root, "--read-only", "--user", "10001:10001",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
            "--tmpfs", "/tmp:rw,nosuid,nodev,noexec,size=256m,mode=0700,uid=10001,gid=10001",
            *mount(home/"app", "/app"), *mount(home/"sdk", "/sdk"),
            "--mount", f"type=volume,source={root}-storage,target=/var/lib/linux-ops", "-w", "/app"]
    return args, env


def start_backend(home: Path, state: State, slot: str, secret: dict[str, str],
                  first: str | None = None, *, peer: bool = False) -> str:
    args, env = app_args(home, state, slot, secret)
    if first:
        setup = {**env, "AUTH_BOOTSTRAP_USERNAME": "admin", "AUTH_BOOTSTRAP_PASSWORD": first}
        code = ("from src.management_app import app, _bootstrap\n"
                "from src.database import create_session_factory\n"
                "s=app.state.runtime_settings\n"
                "with create_session_factory(s.database_url)() as db: _bootstrap(db,s)")
        docker("run", "--rm", *args, *[arg for key in setup for arg in ("-e", key)],
               state["images"]["api"], "python", "-B", "-c", code, env=setup)
    cid = docker("run", "-d", *args, *labels(state, "api"), "--restart", "unless-stopped",
                 "--name", f"{prefix(state)}-api-{slot}" + ("-peer" if peer else ""),
                 *[arg for key in env for arg in ("-e", key)],
                 state["images"]["api"], "python", "-B", "-m", "uvicorn", "src.management_app:app",
                 "--host", "0.0.0.0", "--port", "8000", "--no-access-log", env=env)
    verify_container(state, cid, "api")
    return cid


def start_replicas(home: Path, state: State, slot: str, secret: dict[str, str],
                   target: dict[str, str], first: str | None = None) -> None:
    target["api"] = start_backend(home, state, slot, secret, first)
    wait_api(state, target["api"])
    if state.get("replicas", 1) == 2:
        target["peer"] = start_backend(home, state, slot, secret, peer=True)
        wait_api(state, target["peer"])


def wait_api(state: State, cid: str) -> None:
    verify_container(state, cid, "api")
    probe = "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/api/health',timeout=3)"
    for _ in range(36):
        try:
            docker("exec", cid, "python", "-B", "-c", probe, timeout=8)
            return
        except RuntimeError:
            time.sleep(1)
    raise RuntimeError("management API did not become healthy")


def start_web(home: Path, state: State) -> str:
    root = prefix(state)
    cid = docker("create", "--pull", "never", "--name", root+"-web", *labels(state, "web"),
                 "--network", root+"-web", "--restart", "unless-stopped",
                 "--publish", f"{state['bind']}:{state['port']}:8080", *mount(home/"web", "/srv/web"),
                 *mount(home/"gateway", "/etc/nginx/conf.d"), state["images"]["web"])
    verify_container(state, cid, "web")
    docker("network", "connect", root, cid)
    docker("start", cid)
    return cid


def wait_web(state: State) -> None:
    opener = build_opener(ProxyHandler({}))
    base = f"http://{state['bind']}:{state['port']}"
    for _ in range(20):
        try:
            with opener.open(base+"/api/health", timeout=3) as health, opener.open(base, timeout=3) as entry:
                if health.status == 200 and entry.status == 200 and b"/assets/" in entry.read():
                    return
        except (URLError, TimeoutError, ConnectionError):
            time.sleep(1)
    raise RuntimeError("gateway or management page unavailable")


def validate_db(state: State, cid: str) -> None:
    verify_container(state, cid, "database")
    sql = ("SELECT version_num, (SELECT count(*) FROM pg_tables WHERE schemaname='public') "
           "FROM public.alembic_version;")
    if docker("exec", cid, "psql", "-XqAt", "-U", "postgres", "-d", "management", "-c", sql) != "20261231_61|84":
        raise RuntimeError("unexpected management database version")
