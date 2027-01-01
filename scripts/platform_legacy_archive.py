"""Online backup for the original sentinel database, not a source-site recovery point."""
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Timer

from management_backup import publish
from platform_layout import require
import platform_legacy as legacy
import platform_site as site
from platform_snapshot_runtime import docker
import postgres_restore_drill as drill


@contextmanager
def exported(cid: str) -> Iterator[str]:
    # Keep psql waiting on its last file until both pg_dump and the table counts have imported the snapshot.
    args = ["docker", "--host", "unix:///var/run/docker.sock", "exec", "-i", cid, *legacy.PSQL,
            "-c", "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
            "-c", "SELECT pg_export_snapshot()", "-f", "-"]
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PG", "DOCKER_", "COMPOSE_"))}
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as proc:
        timer = Timer(30, proc.kill)
        timer.start()
        try:
            require(proc.stdout, "missing snapshot connection")
            token = proc.stdout.readline(100).decode().strip()
            require(re.fullmatch(r"[0-9a-fA-F]+-[0-9a-fA-F]+-[0-9]+", token), "snapshot export failed")
            timer.cancel()
            yield token
        finally:
            timer.cancel()
            try:
                proc.communicate(b"ROLLBACK;\n", timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                raise
        require(proc.returncode == 0, "lost snapshot connection")


def write(path: Path, data: bytes) -> str:
    with path.open("xb") as stream:
        if os.name == "posix":
            os.fchmod(stream.fileno(), 0o600)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(data).hexdigest()


def collect(cid: str, staging: Path) -> dict:
    sql = drill.INVENTORY_SQL.replace("READ ONLY;", "READ ONLY;\nSET TRANSACTION SNAPSHOT :'snapshot';", 1)
    require("SET TRANSACTION SNAPSHOT" in sql, "snapshot inventory support required")
    with (staging / "management.dump").open("x+b") as output:
        if os.name == "posix":
            os.fchmod(output.fileno(), 0o600)
        with exported(cid) as token:
            raw = docker("exec", "-i", cid, *legacy.PSQL, "-v", "snapshot=" + token, query=sql, timeout=1800)
            counts = drill.parse_inventory(raw)
            docker("exec", cid, "pg_dump", *legacy.PG, "-Fc", "--snapshot", token, "--no-acl",
                   "--lock-wait-timeout=15s", dest=output, timeout=1800)
        output.seek(0)
        require(output.read(5) == b"PGDMP", "invalid PostgreSQL archive")
        output.seek(0)
        archive = hashlib.file_digest(output, "sha256").hexdigest()
        os.fsync(output.fileno())
    pin = write(staging / "counts.txt", (raw.strip() + "\n").encode())
    return {"tables": len(counts), "rows": sum(counts.values()), "archive_sha256": archive, "counts_sha256": pin}


def backup(home: Path, project: str, before: tuple[dict, str], output: Path) -> dict:
    require(output.is_absolute() and output.resolve() == output and not os.path.lexists(output)
            and output.parent.is_dir() and not output.is_relative_to(home), "new separate output required")
    site.private(output.parent)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        staging = Path(temp)
        summary = collect(before[0]["postgres"], staging)
        require(legacy.discover(home, project) == before, "legacy site changed during backup")
        manifest = {**summary, "format": "sentinel-legacy-pg16-v1", "project": project, "site": before[1],
                    "revision": drill.REVISION, "created_at": datetime.now(timezone.utc).isoformat()}
        pin = write(staging / "manifest.json", json.dumps(manifest, sort_keys=True).encode())
        publish(staging, output)
    return {"status": "backed_up", "manifest_sha256": pin, **summary}
