"""Only synthetic data and dedicated resources owned by this test."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
from typing import Iterator

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import platform_snapshot as snap  # noqa: E402


def installation(home: Path, image: str) -> dict:
    home.mkdir(mode=0o700)
    project = "ops" + secrets.token_hex(10)
    cfg = {"name": project, "volumes": {"database": {}}, "services": {"postgres": {
        "image": image, "volumes": ["database:/var/lib/postgresql/data"], "env_file": ["./database.env"]}}}
    (home / "compose.json").write_bytes(json.dumps(cfg).encode())
    (home / "database.env").write_text("POSTGRES_DB=platform\nPOSTGRES_USER=platform\nPOSTGRES_PASSWORD="
                                       + secrets.token_hex(32) + "\n", encoding="utf-8")
    (home / "database.env").chmod(0o600)
    return {"project": project, "mode": "single", "phase": "ready", "revision": "source",
            "compose_sha256": sha256((home / "compose.json").read_bytes()).hexdigest()}


@pytest.mark.parametrize("key,invalid", [("mode", "multi"), ("project", "wrong"),
                                          ("active_volume", "ops" + "a" * 20 + "_database"),
                                          ("compose_sha256", "b" * 64)])
def test_foreign_sources_rejected_before_docker(tmp_path: Path, key: str, invalid: str) -> None:
    home = tmp_path / "home"
    state = installation(home, "sha256:" + "a" * 64)
    with pytest.raises(ValueError):
        snap.backup(home, {**state, key: invalid}, "a" * 64, tmp_path / "backup")
    assert not (tmp_path / "backup").exists()


def test_existing_or_nested_destination_is_never_written(tmp_path: Path) -> None:
    home = tmp_path / "home"
    state = installation(home, "sha256:" + "a" * 64)
    for dest in (home / "nested", tmp_path, Path("relative")):
        with pytest.raises(ValueError):
            snap.backup(home, state, "a" * 64, dest)
    assert not (home / "nested").exists()


def test_bad_id_on_session_revoke_is_rejected() -> None:
    with pytest.raises(ValueError):
        snap.revoke_sessions("--help")


def test_reject_other_project_wrong_format_or_corrupt_dump_before_start(tmp_path: Path) -> None:
    home = tmp_path / "station"
    state = installation(home, "sha256:" + "a" * 64)
    dest = tmp_path / "point"
    dest.mkdir(mode=0o700)
    dump = dest / "platform.dump"
    dump.write_bytes(b"PGDMPbad")
    dump.chmod(0o600)
    manifest = dest / "manifest.json"
    inventory = {"revision": "20261231_61", "tables": 84, "rows": 1,
                 "counts": {"alembic_version": 1, **{str(k): 0 for k in range(83)}},
                 "index_count": 1, "index_sha256": "b" * 64, "seq_count": 0, "seq_sha256": "a" * 64}
    record = {"format": snap.FORMAT, "project": state["project"], "inventory": inventory,
              "system_id": "123456", "archive_sha256": "c" * 64}
    for updates, msg in (({"format": "linux-ops-encrypted-v1"}, "installation"),
                         ({"project": "ops" + "1" * 20}, "installation"), ({}, "archive digest")):
        manifest.write_bytes(json.dumps({**record, **updates}).encode())
        manifest.chmod(0o600)
        with pytest.raises(ValueError, match=msg):
            snap.restore(home, state, "f" * 64, dest, sha256(manifest.read_bytes()).hexdigest())
    if os.name == "posix":
        dump.chmod(0o644)
        with tempfile.TemporaryFile() as f, pytest.raises(ValueError, match="permissions"):
            snap.read_archive(dest, sha256(manifest.read_bytes()).hexdigest(), state, f)


def docker(*args: str, data: str | None = None) -> str:
    run = subprocess.run(["docker", *args], capture_output=True, input=data.encode() if data else None, timeout=80)
    if run.returncode:
        raise RuntimeError("synthetic Docker setup failed: " + args[0])
    return run.stdout.decode().strip()


def sql(cid: str, query: str) -> str:
    return docker("exec", "-i", cid, "psql", "-XAtq", "-U", "platform", "-d", "platform",
                  "-v", "ON_ERROR_STOP=1", data=query)


@contextmanager
def instance(home: Path, project: str, volume: str, image: str, network: str) -> Iterator[str]:
    cid = docker("run", "-d", "--pull=never", "--rm", "--network", network,
                 "--label", "com.docker.compose.project=" + project, "--label", "com.docker.compose.service=postgres",
                 "--env-file", str(home / "database.env"), "-v", volume + ":/var/lib/postgresql/data", image)
    try:
        for _ in range(120):
            if subprocess.run(["docker", "exec", cid, "pg_isready", "-h", "127.0.0.1", "-U", "platform"],
                              capture_output=True, timeout=10).returncode == 0:
                break
            time.sleep(.2)
        else:
            pytest.fail("test database did not start")
        yield cid
    finally:
        docker("stop", "-t", "6", cid)


@pytest.fixture
def database(tmp_path: Path) -> Iterator[tuple[Path, dict, str]]:
    if os.environ.get("PLATFORM_SNAPSHOT_DOCKER") != "1":
        pytest.skip("requires a disposable local Docker engine")
    home = tmp_path / "test-site"
    image = docker("image", "inspect", "--format", "{{.Id}}", "postgres:16-alpine")
    state = installation(home, image)
    project = state["project"]
    volume = project + "_database"
    network = project + "_private"
    docker("network", "create", "--internal", "--label", "com.docker.compose.project=" + project, network)
    try:
        docker("volume", "create", "--label", "com.docker.compose.project=" + project,
               "--label", "com.docker.compose.volume=database", volume)
        with instance(home, project, volume, image, network) as cid:
            sql(cid, r"""
            CREATE TABLE alembic_version(version_num text PRIMARY KEY);
            INSERT INTO alembic_version VALUES ('20261231_61');
            CREATE TABLE sample(id bigserial PRIMARY KEY, label text UNIQUE NOT NULL);
            INSERT INTO sample(label) VALUES ('alpha'), ('beta');
            SELECT setval('sample_id_seq', 41, false);
            CREATE TABLE auth_sessions(id integer, revoked_at timestamptz);
            INSERT INTO auth_sessions VALUES (1,NULL), (2,now());
            CREATE TABLE users(enabled boolean, role text);
            INSERT INTO users VALUES (true,'admin');
            CREATE TABLE platform_data_jobs(active_key text, status text);
            CREATE TABLE kubernetes_collection_runs(cluster_id varchar(36), state varchar(30));
            CREATE UNIQUE INDEX uq_kubernetes_collection_active ON kubernetes_collection_runs(cluster_id)
                WHERE state IN ('queued', 'running');
            SELECT format('CREATE TABLE item_%s (id int PRIMARY KEY);', n)
              FROM generate_series(1,78) n
            \gexec
            """)
            yield home, state, cid
    finally:
        docker("volume", "rm", volume)
        docker("network", "rm", network)


def test_native_rollback_candidate_is_separate(database: tuple, tmp_path: Path) -> None:
    home, state, cid = database
    dest = tmp_path / "snapshot"
    proof = snap.backup(home, state, cid, dest)
    pin = proof["manifest_sha256"]
    assert sha256((dest / "manifest.json").read_bytes()).hexdigest() == pin
    assert proof["rows"] == 6 and proof["tables"] == 84
    sql(cid, "UPDATE sample SET label='new' WHERE id=1")
    with pytest.raises(ValueError):
        snap.restore(home, state, cid, dest, "f" * 64)
    restored = snap.restore(home, state, cid, dest, pin)
    volume = restored["volume"]
    project = state["project"]
    try:
        assert volume.startswith(project + "_restore_")
        snap.validate_candidate(state, volume)
        assert restored["revoked_sessions"] == 1
        assert sql(cid, "SELECT label FROM sample WHERE id=1") == "new"
        assert sql(cid, "SELECT count(*) FROM auth_sessions WHERE revoked_at IS NULL") == "1"
        assert not docker("ps", "-aq", "--filter", "volume=" + volume)
        image = docker("inspect", "--format", "{{.Image}}", cid)
        with instance(home, project, volume, image, project + "_private") as target:
            with pytest.raises(ValueError, match="in use"):
                snap.validate_candidate(state, volume)
            assert sql(target, "SELECT label FROM sample WHERE id=1") == "alpha"
            assert sql(target, "SELECT count(*) FROM auth_sessions WHERE revoked_at IS NULL") == "0"
            assert sql(target, "INSERT INTO sample(label) VALUES ('after') RETURNING id") == "41"
            sql(target, "INSERT INTO kubernetes_collection_runs VALUES ('one','running'),('one','finished')")
            assert sql(target, "INSERT INTO kubernetes_collection_runs VALUES ('one','queued') "
                               "ON CONFLICT DO NOTHING RETURNING cluster_id") == ""
            expected = snap.inventory(target)
            sql(target, """DROP INDEX uq_kubernetes_collection_active;
                CREATE UNIQUE INDEX uq_kubernetes_collection_active ON kubernetes_collection_runs(cluster_id)
                    WHERE state IN ('queued', 'finished')""")
            assert snap.inventory(target)["index_sha256"] != expected["index_sha256"]
    finally:
        docker("volume", "rm", volume)
    assert snap.revoke_sessions(cid) == 1
    assert snap.revoke_sessions(cid) == 0


def test_invalid_restore_leaves_source_unchanged(database: tuple, tmp_path: Path) -> None:
    home, state, cid = database
    dest = tmp_path / "snapshot"
    sql(cid, "INSERT INTO platform_data_jobs VALUES ('occupied','running')")
    with pytest.raises(ValueError):
        snap.backup(home, state, cid, dest)
    assert not dest.exists()
    sql(cid, "UPDATE platform_data_jobs SET active_key=NULL, status='completed'")
    proof = snap.backup(home, state, cid, dest)
    manifest = dest / "manifest.json"
    metadata = json.loads(manifest.read_bytes())
    metadata["inventory"]["seq_sha256"] = "f" * 64
    manifest.write_bytes(json.dumps(metadata).encode())
    with pytest.raises(ValueError, match="inventory"):
        snap.restore(home, state, cid, dest, sha256(manifest.read_bytes()).hexdigest())
    assert not docker("volume", "ls", "-q", "--filter", "label=io.workposition.restore=" + state["project"])
    assert sql(cid, "SELECT count(*) FROM sample") == "2"
    assert proof["tables"] == 84
