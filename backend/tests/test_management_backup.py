"""Use MANAGEMENT_BACKUP_TEST_DOCKER=1 only with a local disposable Docker engine."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from typing import Iterator

import pytest


TOOL = Path(__file__).resolve().parents[2] / "scripts" / "management_backup.py"
SITE = secrets.token_hex(16)


def invoke(action: str, target: str, directory: Path, digest: str = "",
           site: str = SITE, error: str = "") -> dict[str, object]:
    args = [sys.executable, str(TOOL), action, "--container", target, "--install-id", site,
            "--directory", str(directory)]
    if digest:
        args.extend(["--manifest-sha256", digest])
    result = subprocess.run(args, capture_output=True, timeout=120, text=True)
    if error:
        assert result.returncode and error in result.stderr and not result.stdout, result
        return {}
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_archive_requires_independent_manifest_and_archive_hash_before_inspect(tmp_path: Path) -> None:
    raw = b"PGDMP" + bytes(24)
    manifest = json.dumps({"install_id": SITE, "archive_sha256": hashlib.sha256(raw).hexdigest()}).encode()
    (tmp_path / "manifest.json").write_bytes(manifest)
    (tmp_path / "management.dump").write_bytes(raw[:-2])
    digest = hashlib.sha256(manifest).hexdigest()
    invoke("restore", "unavailable", tmp_path, "0" * 64, error="manifest digest")
    invoke("restore", "unavailable", tmp_path, digest, error="archive digest")


def test_backup_never_replaces_existing_directory_or_accepts_options(tmp_path: Path) -> None:
    invoke("backup", "unavailable", tmp_path, error="exists")
    invoke("backup", "name:port", tmp_path / "new", error="container")
    invoke("backup", "invalid", tmp_path / "new", site="other", error="install")
    assert list(tmp_path.iterdir()) == []


def docker(*args: str, sql: str | None = None) -> str:
    return subprocess.run(["docker", *args], text=True, capture_output=True, check=True,
                          input=sql, timeout=60).stdout.strip()


def query(cid: str, sql: str, db: str = "management") -> str:
    return docker("exec", "-i", cid, "psql", "-U", "postgres", "-d", db, "-XAtq",
                  "-v", "ON_ERROR_STOP=1", sql=sql)


@contextmanager
def disposable() -> Iterator[str]:
    if os.environ.get("MANAGEMENT_BACKUP_TEST_DOCKER") != "1":
        pytest.skip("local Docker rehearsal is opt-in")
    volume = docker("volume", "create", "qa-backup-" + secrets.token_hex(12))
    try:
        cid = docker("run", "--pull=never", "-d", "--rm", "--network=none", "-e",
                     "POSTGRES_HOST_AUTH_METHOD=trust", "--label", "io.workposition.install=" + SITE,
                     "--label", "io.workposition.role=database", "-v", volume + ":/var/lib/postgresql/data",
                     "postgres:16-alpine", "postgres", "-c", "listen_addresses=")
        try:
            for _ in range(100):
                if "PostgreSQL init process complete" in docker("logs", cid):
                    try:
                        if query(cid, "SELECT 1;", "postgres") == "1":
                            break
                    except subprocess.CalledProcessError:
                        if docker("inspect", "--format", "{{.State.Running}}", cid) != "true":
                            raise
                time.sleep(0.3)
            else:
                pytest.fail("temporary PostgreSQL not ready")
            query(cid, "CREATE ROLE manager LOGIN; CREATE DATABASE management OWNER manager;", "postgres")
            yield cid
        finally:
            docker("stop", "-t", "5", cid)
    finally:
        docker("volume", "rm", volume)


@pytest.fixture
def database() -> Iterator[str]:
    with disposable() as cid:
        yield cid


@pytest.fixture
def source(database: str) -> str:
    query(database, """
        SET ROLE manager;
        CREATE TABLE alembic_version(version_num text PRIMARY KEY);
        INSERT INTO alembic_version VALUES ('20261231_61');
        CREATE TABLE sample(id bigserial PRIMARY KEY, tag text UNIQUE NOT NULL);
        INSERT INTO sample(tag) VALUES ('alpha'),('beta');
        SELECT setval('sample_id_seq', 42, false);
        CREATE SEQUENCE unused;
        SELECT format('CREATE TABLE item_%s (id int PRIMARY KEY);', n)
        FROM generate_series(1,82) n
        \\gexec
    """)
    return database


@pytest.fixture
def target() -> Iterator[str]:
    with disposable() as cid:
        yield cid


def test_backup_and_restore_to_empty_candidate_only(source: str, target: str, tmp_path: Path) -> None:
    dest = tmp_path / "snapshot"
    invoke("backup", source, dest, site="a" * 32, error="label")
    assert not dest.exists()
    result = invoke("backup", source, dest)
    digest = str(result["manifest_sha256"])
    assert result["rows"] == 3 and result["tables"] == 84
    assert digest == hashlib.sha256((dest / "manifest.json").read_bytes()).hexdigest()
    assert {p.name for p in dest.iterdir()} == {"manifest.json", "management.dump"}
    invoke("restore", source, dest, digest, error="source")
    invoke("restore", target, dest, digest, site="b" * 32, error="install")
    assert query(target, "SELECT count(*) FROM pg_tables WHERE schemaname='public';") == "0"
    restored = invoke("restore", target, dest, digest)
    assert restored["status"] == "verified" and restored["rows"] == 3
    assert query(target, "SET ROLE manager; INSERT INTO sample(tag) VALUES ('ok') RETURNING id;") == "42"
    invoke("restore", target, dest, digest, error="empty")
    assert query(target, "SELECT count(*) FROM sample;") == "3"
    assert query(source, "SELECT count(*) FROM sample;") == "2"


def test_invalid_source_leaves_no_package(database: str, tmp_path: Path) -> None:
    query(database, "SET ROLE manager; CREATE TABLE test(id int);")
    invoke("backup", database, tmp_path / "new", error="inventory")
    assert list(tmp_path.iterdir()) == []


def test_live_session_blocks_backup_and_inconsistent_evidence_blocks_acceptance(
    source: str, target: str, tmp_path: Path,
) -> None:
    dest = tmp_path / "snapshot"
    with subprocess.Popen(["docker", "exec", "-i", source, "psql", "-U", "postgres", "-d", "management",
                           "-XAtq", "-c", "SELECT 1", "-f", "-"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as busy:
        assert busy.stdout is not None and busy.stdout.readline().strip() == b"1"
        try:
            invoke("backup", source, dest, error="not idle")
            assert not dest.exists()
        finally:
            busy.communicate(b"\\q\n", timeout=10)
    invoke("backup", source, dest)
    manifest = dest / "manifest.json"
    data = json.loads(manifest.read_bytes())
    data["inventory"]["seq_sha256"] = "f" * 64
    manifest.write_bytes(json.dumps(data).encode())
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    invoke("restore", target, dest, digest, error="restored inventory differs")
    assert query(source, "SELECT count(*) FROM sample;") == "2"
