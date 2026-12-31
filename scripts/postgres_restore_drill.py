"""Check a trusted pg_dump -Fc archive in a disposable PostgreSQL 16 instance."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import BinaryIO, Iterator

REVISION = "20261231_61"
TABLES = 84
INVENTORY_SQL = r"""
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT format('SELECT %L, count(*) FROM public.%I;', tablename, tablename)
FROM pg_catalog.pg_tables WHERE schemaname='public' ORDER BY tablename
\gexec
ROLLBACK;
"""


def check_archive(stream: BinaryIO, expected: str) -> None:
    if stream.read(5) != b"PGDMP":
        raise ValueError("archive format must be pg_dump -Fc")
    stream.seek(0)
    if hashlib.file_digest(stream, "sha256").hexdigest() != expected.lower():
        raise ValueError("archive digest mismatch")
    stream.seek(0)


def inventory(rows: object) -> dict[str, int]:
    if not isinstance(rows, dict) or len(rows) != TABLES or rows.get("alembic_version") != 1:
        raise ValueError("incomplete inventory")
    if any(not re.fullmatch(r"[a-z_][a-z0-9_]*", key) or type(count) is not int or count < 0
           for key, count in rows.items()):
        raise ValueError("invalid inventory")
    return rows


def compare(revision: str, expected: dict[str, int], restored: dict[str, int]) -> dict[str, str | int]:
    if revision != REVISION:
        raise ValueError("database revision mismatch")
    if restored != expected:
        raise ValueError("table names or row counts differ")
    return {"revision": revision, "tables": len(restored), "rows": sum(restored.values())}


def docker(*args: str, stream: BinaryIO | None = None, timeout: int = 45,
           env: dict[str, str] | None = None, sql: str | None = None) -> str:
    result = subprocess.run(
        ["docker", *args], input=sql.encode() if sql else None, stdin=stream,
        capture_output=True, timeout=timeout, env=env,
    )
    if result.returncode:
        raise RuntimeError(f"docker {args[0]} failed (exit {result.returncode})")
    return result.stdout.decode().strip()


@contextmanager
def disposable(image: str) -> Iterator[str]:
    if not re.fullmatch(r"postgres:16(?:-alpine)?|sha256:[a-f0-9]{64}", image):
        raise ValueError("use a local PostgreSQL 16 image")
    name = "management-restore-" + secrets.token_hex(8)
    cid = docker("run", "--rm", "--pull", "never", "-d", "--name", name, "--network", "none",
                 "--tmpfs", "/var/lib/postgresql/data:rw,size=2g", "--memory", "3g", "--pids-limit", "256",
                 "-e", "POSTGRES_DB=drill", "-e", "POSTGRES_PASSWORD",
                 image, "postgres", "-c", "listen_addresses=",
                 env={**os.environ, "POSTGRES_PASSWORD": secrets.token_hex(32)})
    if not re.fullmatch(r"[a-f0-9]{64}", cid):
        raise RuntimeError("missing temporary database ID")
    try:
        for _ in range(80):
            if "PostgreSQL init process complete" in docker("logs", cid):
                try:
                    version = query(cid, "SHOW server_version_num;")
                except RuntimeError:
                    if docker("inspect", "--format", "{{.State.Running}}", cid) != "true":
                        raise
                else:
                    if not version.startswith("16"):
                        raise ValueError("PostgreSQL 16 required")
                    yield cid
                    return
            time.sleep(0.5)
        raise RuntimeError("temporary database not ready")
    finally:
        docker("stop", "-t", "5", cid)


def query(container: str, sql: str) -> str:
    return docker("exec", "-i", container, "psql", "-X", "-U", "postgres", "-d", "drill",
                  "-qAt", "-v", "ON_ERROR_STOP=1", sql=sql, timeout=300)


def restore(archive: Path, digest: str, counts: dict[str, int], image: str) -> dict[str, str | int]:
    expected = inventory(counts)
    with archive.open("rb") as source:
        check_archive(source, digest)
        with disposable(image) as cid:
            docker("exec", "-i", cid, "pg_restore", "--exit-on-error", "--single-transaction",
                   "--no-owner", "--no-acl", "-U", "postgres", "-d", "drill", stream=source, timeout=900)
            version = query(cid, "SELECT version_num FROM public.alembic_version;")
            invalid = query(cid, """
                SELECT (SELECT count(*) FROM pg_index WHERE NOT indisvalid)
                     + (SELECT count(*) FROM pg_constraint WHERE NOT convalidated);
            """)
            if invalid != "0":
                raise ValueError("invalid indexes or constraints")
            actual = parse_inventory(query(cid, INVENTORY_SQL))
            return compare(version, expected, actual)


def parse_inventory(raw: str) -> dict[str, int]:
    pairs = [line.split("|") for line in raw.strip().splitlines()]
    if len(pairs) != TABLES:
        raise ValueError("incomplete inventory")
    return inventory({name: int(count) for name, count in pairs})


def main() -> int:
    if sys.argv[1:] == ["--inventory-sql"]:
        print(INVENTORY_SQL)
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--counts", type=Path, required=True, help="psql -XqAt table|count inventory")
    parser.add_argument("--image", default="postgres:16-alpine")
    args = parser.parse_args()
    try:
        rows = parse_inventory(args.counts.read_text(encoding="utf8"))
        result = restore(args.archive, args.sha256, rows, args.image)
        print(json.dumps({"status": "verified", "engine": "postgresql-16", **result}))
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
        print("Verification failed:", str(exc) if isinstance(exc, (RuntimeError, ValueError)) else type(exc).__name__,
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
