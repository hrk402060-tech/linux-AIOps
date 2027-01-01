"""Opt-in local HA exercise with two full backend containers and an ephemeral TLS database."""
import base64
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from io import BytesIO
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
import time

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import hashes, serialization
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import platform_ha as ha  # noqa: E402

IMAGE = os.environ.get("OPS_TEST_HA_IMAGE", "")
PG = "postgres:16-alpine"
HOST = "primary.pg.test"
pytestmark = pytest.mark.skipif(not IMAGE, reason="set OPS_TEST_HA_IMAGE to a cached full backend")


def docker(*args: str, data: bytes | None = None, env: dict | None = None) -> str:
    result = subprocess.run(["docker", *args], capture_output=True, input=data, timeout=120,
                            env={**os.environ, **(env or {})})
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} failed ({result.returncode})")
    return result.stdout.decode().strip()


def tls(container: str, directory: Path) -> None:
    key = rsa.generate_private_key(65537, 2048)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, HOST)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(hours=2))
            .public_key(key.public_key()).add_extension(x509.SubjectAlternativeName([x509.DNSName(HOST)]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True).sign(key, hashes.SHA256()))
    public = cert.public_bytes(serialization.Encoding.PEM)
    private = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    (directory / "ca.crt").write_bytes(public)
    uid = int(docker("run", "--rm", "--network", "none", "--pull", "never", "--entrypoint", "id", PG, "-u", "postgres"))
    data = BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for path, blob in (("tls.key", private), ("tls.crt", public)):
            item = tarfile.TarInfo(path)
            item.uid, item.gid, item.size, item.mode = uid, uid, len(blob), 0o600
            archive.addfile(item, BytesIO(blob))
    docker("cp", "-a", "-", container + ":/opt", data=data.getvalue())


def sql(pg: str, command: str, env: dict | None = None) -> str:
    flags = ["-e", "SITE_PASSWORD"] if env else []
    return docker("exec", "-i", *flags, pg, "psql", "-XAtq", "-U", "postgres", "-v", "ON_ERROR_STOP=1",
                  data=command.encode(), env=env)


def database(stack: ExitStack, project: str, directory: Path, password: str) -> str:
    pg = docker("create", "--network", project, "--network-alias", HOST, "--pull", "never",
                "--tmpfs", "/var/lib/postgresql/data", "--memory", "320m", "-e", "POSTGRES_PASSWORD", PG,
                "postgres", "-c", "ssl=on", "-c", "ssl_cert_file=/opt/tls.crt", "-c", "ssl_key_file=/opt/tls.key",
                env={"POSTGRES_PASSWORD": secrets.token_hex(24)})
    stack.callback(docker, "rm", "-f", pg)
    tls(pg, directory)
    docker("start", pg)
    for _ in range(30):
        if "PostgreSQL init process complete" in docker("logs", pg):
            break
        time.sleep(0.5)
    else:
        pytest.fail("temporary PostgreSQL did not start")
    sql(pg, "\\getenv p SITE_PASSWORD\nCREATE ROLE site_owner LOGIN PASSWORD :'p';\n"
        "CREATE DATABASE site_ha OWNER site_owner;", {"SITE_PASSWORD": password})
    return pg


def instance(stack: ExitStack, project: str, directory: Path, site: dict, credentials: dict,
             init: bool = False) -> str:
    config = ha.config_map(site, "backend")
    pod = ha.init(site, config)["spec"]["template"]["spec"] if init else ha.pod(site, "backend", config)
    item = pod["containers"][0]
    env = {e["name"]: e["value"] if "value" in e else credentials[e["name"]] for e in item["env"]}
    flags = [arg for key in env for arg in ("-e", key)]
    cid = docker("run", "-d", "--pull", "never", "--read-only", "--tmpfs", "/tmp", "--user", "10001:10001",
                 "--network", project, "--memory", "480m", "--cap-drop", "ALL", "-w", item["workingDir"],
                 "--mount", f"type=bind,source={directory},target=/etc/pg-ca,readonly",
                 "--mount", f"type=bind,source={ROOT / 'scripts'},target=/opt/ops,readonly",
                 "--mount", f"type=volume,source={project},target=/var/lib/linux-ops,volume-nocopy",
                 *flags, "--entrypoint", item["command"][0], IMAGE, *item["command"][1:], env=env)
    stack.callback(docker, "rm", "-f", cid)
    return cid


def ready(cid: str) -> bool:
    result = subprocess.run(["docker", "exec", cid, "python", "-B", ha.RUNNER, "ready"],
                            capture_output=True, timeout=8)
    return result.returncode == 0


def owner(pg: str, candidates: list[str]) -> str:
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        running = [cid for cid in candidates if docker("inspect", "--format", "{{.State.Running}}", cid) == "true"]
        if not running:
            pytest.fail("all HA processes stopped")
        holders = sql(pg, "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted"
                          " AND classid=184120163 AND objid=726705 AND objsubid=2;")
        assert holders in ("0", "1")
        active = [cid for cid in running if ready(cid)]
        if active:
            assert len(active) == 1 and holders == "1"
            return active[0]
        time.sleep(0.5)
    pytest.fail("no full platform instance became ready")


def test_actual_pg_loss_fences_old_owner_and_standby_takes_over(tmp_path: Path) -> None:
    assert not os.environ.get("DOCKER_HOST") and not os.environ.get("DOCKER_CONTEXT")
    context = docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    assert context.startswith(("unix:///", "npipe:////./pipe/")) and docker("version", "--format", "{{.Server.Os}}") == "linux"
    project = "platform-ha-test-" + secrets.token_hex(8)
    print(f"Isolated resource label: {project}", flush=True)
    credentials = {"PGPASSWORD": secrets.token_hex(24), "API_ADMIN_TOKEN": secrets.token_hex(24),
                   "CREDENTIAL_MASTER_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
                   "AUTH_BOOTSTRAP_PASSWORD": secrets.token_hex(20) + "Hm8!"}
    with ExitStack() as stack:
        docker("network", "create", "--internal", project)
        stack.callback(docker, "network", "rm", project)
        docker("volume", "create", project)
        stack.callback(docker, "volume", "rm", project)
        docker("run", "--rm", "--pull", "never", "--network", "none", "--user", "0",
               "--mount", f"type=volume,source={project},target=/data,volume-nocopy", "--entrypoint", "chown",
               PG, "10001:10001", "/data")
        pg = database(stack, project, tmp_path, credentials["PGPASSWORD"])
        oid = int(sql(pg, "SELECT oid FROM pg_database WHERE datname='site_ha';"))
        site = {"database": {"rw_host": HOST, "port": 5432, "database": "site_ha", "user": "site_owner",
                             "database_oid": oid}, "namespace": "qa-ha", "origin": "https://ops.example.test",
                "images": {"backend": IMAGE}}
        init = instance(stack, project, tmp_path, site, credentials, init=True)
        assert docker("wait", init) == "0"
        candidates = [instance(stack, project, tmp_path, site, credentials) for _ in range(2)]
        initial = owner(pg, candidates)
        standby, = [cid for cid in candidates if cid != initial]
        assert docker("inspect", "--format", "{{.State.Running}}", standby) == "true"
        assert sql(pg, "SELECT pg_terminate_backend(pid) FROM pg_locks WHERE locktype='advisory' AND granted "
                       "AND classid=184120163 AND objid=726705 AND objsubid=2;") == "t"
        assert docker("wait", initial) == "1"
        assert owner(pg, [standby]) == standby
