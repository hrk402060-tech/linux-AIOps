"""Synthetic media only. Opt into disposable local Docker with MANAGEMENT_MEDIA_TEST_DOCKER=1."""
import base64
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from typing import Iterator
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
try:
    import management_media as media
    from management_runtime import LABEL, ROLE, docker, labels, prefix, verify_container, wait_pg
finally:
    sys.path.pop(0)


def artifact() -> tuple[dict, bytes]:
    identifier = str(uuid4())
    nonce = secrets.token_bytes(12)
    encrypted = AESGCM(AESGCM.generate_key(bit_length=256)).encrypt(nonce, b"synthetic", identifier.encode())
    data = json.dumps({"format": "linux-ops-encrypted-v1", "id": identifier, "key_version": "qa",
                       "nonce": base64.b64encode(nonce).decode(),
                       "ciphertext": base64.b64encode(encrypted).decode()}).encode()
    return {"id": identifier, "filename": identifier + ".aiops", "bytes": len(data),
            "artifact_directory": "/var/lib/linux-ops/backups", "sha256": hashlib.sha256(data).hexdigest()}, data


@pytest.fixture
def item(tmp_path: Path) -> dict:
    record, raw = artifact()
    path = tmp_path / record["filename"]
    path.write_bytes(raw)
    path.chmod(0o600)
    return record


@pytest.mark.parametrize("change", [{"id": "invalid"}, {"filename": "../outside.aiops"},
                                    {"artifact_directory": "/var/lib/linux-ops/backups/."},
                                    {"sha256": "a" * 64}, {"bytes": True}, {"bytes": 32 * 1024**2 + 1},
                                    {"bytes": 0}, {"bytes": 1.0}, {"extra": 1}])
def test_reject_invalid_manifest_before_docker(tmp_path: Path, item: dict, change: dict) -> None:
    with pytest.raises(ValueError):
        media.import_media({}, "", tmp_path, [{**item, **change}])


def test_exact_canonical_inventory_and_no_hard_links(tmp_path: Path, item: dict) -> None:
    media.validate_media(tmp_path, [item])
    with pytest.raises(ValueError):
        media.validate_media(tmp_path, [item, item])
    other, raw = artifact()
    path = tmp_path / other["filename"]
    path.write_bytes(raw)
    path.chmod(0o600)
    with pytest.raises(ValueError):
        media.validate_media(tmp_path, [item])
    ordered = sorted([item, other], key=lambda row: row["id"])
    media.validate_media(tmp_path, ordered)
    with pytest.raises(ValueError):
        media.validate_media(tmp_path, ordered[::-1])
    path.unlink()
    path.hardlink_to(tmp_path / item["filename"])
    with pytest.raises(ValueError):
        media.validate_media(tmp_path, ordered)
    path.unlink()
    with pytest.raises(ValueError):
        media.validate_media(tmp_path, ordered)


def test_matching_hash_does_not_allow_plaintext_or_foreign_envelope(tmp_path: Path, item: dict) -> None:
    path = tmp_path / item["filename"]
    for data in (b"not encrypted", artifact()[1]):
        path.write_bytes(data)
        forged = {**item, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        with pytest.raises(ValueError):
            media.validate_media(tmp_path, [forged])


def test_export_never_reuses_media_or_accepts_mount_options(tmp_path: Path, item: dict) -> None:
    with pytest.raises(ValueError):
        media.export_media({}, "", tmp_path)
    with pytest.raises(ValueError):
        media.validate_media(Path("relative"), [])
    alias = tmp_path / "name,ro"
    alias.mkdir(mode=0o700)
    with pytest.raises(ValueError):
        media.validate_media(alias, [])


def cleanup_volume(state: dict, role: str, name: str) -> None:
    attrs = json.loads(docker("volume", "inspect", "--format", "{{json .Labels}}", name))
    assert attrs[LABEL] == state["id"] and attrs[ROLE] == role
    docker("volume", "rm", name)


def cleanup_db(state: dict, cid: str) -> None:
    verify_container(state, cid, "database")
    docker("stop", "-t", "5", cid)


def query(cid: str, sql: str, database: str = "management", *args: str) -> str:
    return docker("exec", "-i", cid, "psql", "-U", "postgres", "-d", database, "-XqAt",
                  "-v", "ON_ERROR_STOP=1", *args, data=sql.encode())


@contextmanager
def disposable() -> Iterator[tuple[dict, str]]:
    if os.environ.get("MANAGEMENT_MEDIA_TEST_DOCKER") != "1":
        pytest.skip("local Docker media rehearsal is opt-in")
    host = os.environ.get("DOCKER_HOST") or docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    assert host.startswith(("unix:///", "npipe:////./pipe/"))
    api = docker("image", "inspect", "--format", "{{.Id}}", "python:3.12-slim")
    state = {"id": secrets.token_hex(16), "images": {"api": api}}
    with ExitStack() as stack:
        for role in ("storage", "database"):
            name = prefix(state) + "-" + role
            assert not docker("volume", "ls", "-q", "--filter", "name=^" + name + "$")
            docker("volume", "create", *labels(state, role), name)
            stack.callback(cleanup_volume, state, role, name)
        cid = docker("run", "--pull", "never", "--rm", "-d", "--network", "none", *labels(state, "database"),
                     "--mount", f"type=volume,src={prefix(state)}-database,dst=/var/lib/postgresql/data",
                     "-e", "POSTGRES_HOST_AUTH_METHOD=trust", "postgres:16-alpine", "postgres", "-c", "listen_addresses=")
        stack.callback(cleanup_db, state, cid)
        wait_pg(cid)
        query(cid, "CREATE ROLE manager LOGIN; CREATE DATABASE management OWNER manager;", "postgres")
        query(cid, """SET ROLE manager;
              CREATE TABLE platform_data_jobs (id text PRIMARY KEY, kind text, status text,
                                               artifact_directory text, result json);
              INSERT INTO platform_data_jobs VALUES ('ignore1', 'backup', 'failed', NULL, NULL),
                                                      ('ignore2', 'verify_backup', 'completed', NULL, NULL);
              """)
        in_volume(state, "os.chown('/store',10001,10001); os.chmod('/store',0o700)")
        yield state, cid


def in_volume(state: dict, program: str, data: bytes = b"") -> str:
    return docker("run", "-i", "--rm", "--network", "none", "--pull", "never",
                  "--mount", f"type=volume,src={prefix(state)}-storage,dst=/store",
                  state["images"]["api"], "python", "-I", "-c",
                  "import sys, os, pathlib\nroot = pathlib.Path('/store/backups')\n" + program, data=data)


def add_record(cid: str, record: dict) -> None:
    query(cid, """SET ROLE manager;
          INSERT INTO platform_data_jobs VALUES (:'id', 'backup','completed', :'dir', :'result'::json);""",
          "management", "-v", "id=" + record["id"], "-v", "dir=" + record["artifact_directory"],
          "-v", "result=" + json.dumps({key: record[key] for key in ("filename", "bytes", "sha256")}))


def test_offline_volume_transfer_ownership_and_tamper(tmp_path: Path) -> None:
    with disposable() as (source, src), disposable() as (target, dst):
        assert media.export_media(source, src, tmp_path) == []
        with pytest.raises(ValueError):
            media.export_media(source, dst, tmp_path)
        media.import_media(target, dst, tmp_path, [])
        entries = [artifact(), artifact()]
        records = sorted([row for row, raw in entries], key=lambda row: row["id"])
        in_volume(source, """root.mkdir(mode=0o700)
os.chown(root,10001,10001)
(root / 'unlisted').symlink_to('/absent')
""")
        for row, raw in entries:
            add_record(src, row)
            in_volume(source, f"""p = root / {row['filename']!r}
p.write_bytes(sys.stdin.buffer.read())
p.chmod(0o600)
os.chown(p,10001,10001)
""", raw)
        assert media.export_media(source, src, tmp_path) == records
        assert {p.name for p in tmp_path.iterdir()} == {r["filename"] for r in records}
        with pytest.raises(ValueError):
            media.import_media(target, dst, tmp_path, records)
        for row in records:
            add_record(dst, row)
        path = tmp_path / entries[0][0]["filename"]
        path.write_bytes(b"x" * len(entries[0][1]))
        with pytest.raises(ValueError):
            media.import_media(target, dst, tmp_path, records)
        path.write_bytes(entries[0][1])
        media.import_media(target, dst, tmp_path, records)
        in_volume(target, """assert len(list(root.iterdir())) == 2
for p in [root, *root.iterdir()]:
    s = p.stat()
    assert (s.st_uid, s.st_gid, s.st_mode & 0o777) == (10001,10001,0o700 if p == root else 0o600)
""")
        roundtrip = tmp_path.parent / ("again-" + secrets.token_hex(8))
        roundtrip.mkdir(mode=0o700)
        assert media.export_media(target, dst, roundtrip) == records
        for row, raw in entries:
            assert (roundtrip / row["filename"]).read_bytes() == raw
        with pytest.raises((ValueError, RuntimeError)):
            media.import_media(target, dst, tmp_path, records)
        in_volume(source, f"""p = root / {records[0]['filename']!r}
p.rename(root / 'unexpected')
p.symlink_to(root / 'unexpected')
""")
        blocked = tmp_path.parent / ("blocked-" + secrets.token_hex(8))
        blocked.mkdir(mode=0o700)
        with pytest.raises((ValueError, RuntimeError)):
            media.export_media(source, src, blocked)
        assert not list(blocked.iterdir())
