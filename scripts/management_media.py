"""Transfer only completed, encrypted management backups while application writes are stopped."""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import stat
from uuid import UUID

import management_backup as pg
from management_runtime import LABEL, ROLE, State, docker, prefix

MAX_RECORDS = 2048
MAX_ITEM = 32 * 1024**2  # platform_data_backup.MAX_ARTIFACT_BYTES
MAX_TOTAL = 8 * 1024**3
FIELDS = {"id", "filename", "sha256", "bytes", "artifact_directory"}
QUERY = """
BEGIN READ ONLY;
SET LOCAL ROLE manager;
SET LOCAL search_path = pg_catalog;
SELECT json_build_object('id', id, 'artifact_directory', artifact_directory,
    'filename', CASE WHEN octet_length(result->>'filename') <= 42 THEN result->'filename' END,
    'sha256', CASE WHEN octet_length(result->>'sha256') <= 64 THEN result->'sha256' END,
    'bytes', CASE WHEN octet_length(result->>'bytes') <= 8 THEN result->'bytes' END)
FROM public.platform_data_jobs WHERE kind = 'backup' AND status = 'completed'
ORDER BY id COLLATE "C" LIMIT :row_limit;
ROLLBACK;
"""


def _validate_records(records: list[dict]) -> None:
    pg.require(isinstance(records, list) and len(records) <= MAX_RECORDS, "invalid media inventory size")
    previous, total = "", 0
    for row in records:
        pg.require(isinstance(row, dict) and set(row) == FIELDS, "unexpected media fields")
        key, size, digest = row["id"], row["bytes"], row["sha256"]
        pg.require(isinstance(key, str) and len(key) == 36 and str(UUID(key, version=4)) == key
                   and key > previous, "invalid, duplicated or unordered backup ID")
        pg.require(row["artifact_directory"] == "/var/lib/linux-ops/backups"
                   and row["filename"] == key + ".aiops", "invalid backup path")
        pg.require(isinstance(digest, str) and bool(re.fullmatch("[a-f0-9]{64}", digest)),
                   "invalid backup digest")
        pg.require(type(size) is int and 0 < size <= MAX_ITEM, "invalid backup size")
        total += size
        pg.require(total <= MAX_TOTAL, "media exceeds total size limit")
        previous = key


def _envelope(raw: bytes, row: dict) -> None:
    if len(raw) != row["bytes"] or hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("backup digest or size mismatch")
    obj = json.loads(raw)
    if not (isinstance(obj, dict) and set(obj) == {"id", "format", "key_version", "nonce", "ciphertext"}
            and all(isinstance(value, str) and value for value in obj.values())
            and obj["id"] == row["id"] and obj["format"] == "linux-ops-encrypted-v1"
            and len(base64.b64decode(obj["nonce"], validate=True)) == 12
            and len(base64.b64decode(obj["ciphertext"], validate=True)) > 16):
        raise ValueError("invalid encrypted backup envelope")


def _read_file(root: int | Path, row: dict, stored: bool = False) -> bytes:
    name = row["filename"]
    location = root / name if isinstance(root, Path) else name
    parent = None if isinstance(root, Path) else root
    before = os.stat(location, dir_fd=parent, follow_symlinks=False)
    if not (stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_size == row["bytes"]):
        raise ValueError("expected an unlinked regular backup file of recorded size")
    if stored and (before.st_uid, before.st_gid, stat.S_IMODE(before.st_mode)) != (10001, 10001, 0o600):
        raise ValueError("wrong stored file permissions")
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(location, flags, dir_fd=parent), "rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(before, opened) or opened.st_nlink != 1:
            raise ValueError("backup file changed")
        raw = stream.read(row["bytes"] + 1)
    _envelope(raw, row)
    return raw


def _directory(directory: Path, records: list[dict]) -> None:
    pg.require(directory.is_absolute() and directory.resolve() == directory and directory.is_dir()
               and not any(c in str(directory) for c in ',\r\n"'), "invalid media directory")
    if os.name == "posix":
        pg.require(directory.stat().st_uid == os.geteuid() and not directory.stat().st_mode & 0o077,
                   "private media directory required")
    pending = {row["filename"] for row in records}
    with os.scandir(directory) as entries:
        for entry in entries:
            pg.require(entry.name in pending, "unexpected media file")
            pending.remove(entry.name)
    pg.require(not pending, "missing media file")


def validate_media(directory: Path, records: list[dict]) -> None:
    """Preflight untrusted media without starting containers or touching application state."""
    _validate_records(records)
    _directory(directory, records)
    if os.name != "posix":
        for row in records:
            _read_file(directory, row)
        return
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for row in records:
            _read_file(descriptor, row)
    finally:
        os.close(descriptor)


def _write_file(target: int, row: dict, raw: bytes, importing: bool) -> None:
    flags = os.O_WRONLY | os.O_NOFOLLOW | os.O_EXCL | os.O_CREAT
    with os.fdopen(os.open(row["filename"], flags, 0o600, dir_fd=target), "wb") as out:
        out.write(raw)
        out.flush()
        if importing:
            os.fchmod(out.fileno(), 0o600)
            os.fchown(out.fileno(), 10001, 10001)
        os.fsync(out.fileno())
    _read_file(target, row, importing)


def _transfer(records: list[dict], importing: bool) -> None:
    # Only these two mounts are available to the short-lived worker. Never follow a volume symlink.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    volume = os.open("/store", flags)
    media = os.open("/media", flags)
    info = os.fstat(volume)
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (10001, 10001, 0o700):
        raise ValueError("wrong storage owner or permissions")
    allowed = {row["filename"] for row in records} if importing else set()
    if set(os.listdir(media)) != allowed or (importing and os.listdir(volume)):
        raise ValueError("incorrect media or nonempty destination")
    if not records:
        return
    if importing:
        os.mkdir("backups", mode=0o700, dir_fd=volume)
    backups = os.open("backups", flags, dir_fd=volume)
    if importing:
        os.fchmod(backups, 0o700)
        os.fchown(backups, 10001, 10001)
    info = os.fstat(backups)
    if (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode)) != (10001, 10001, 0o700):
        raise ValueError("wrong backup directory permissions")
    source, target = (media, backups) if importing else (backups, media)
    for row in records:
        _write_file(target, row, _read_file(source, row, not importing), importing)
    os.fsync(target)
    if importing:
        os.fsync(volume)


def _volume(state: State, importing: bool) -> str:
    name = prefix(state) + "-storage"
    template = ('{{.Name}} {{.Driver}} {{.Scope}} {{len .Options}} '
                '{{index .Labels "io.workposition.install"}} {{index .Labels "io.workposition.role"}}')
    fields = docker("volume", "inspect", "--format", template, name).split()
    pg.require(fields == [name, "local", "local", "0", state["id"], "storage"],
               "wrong storage volume or ownership")
    clients = docker("ps", "-aq", "--no-trunc", "--filter", "volume=" + name).splitlines()
    pg.require(not importing or not clients, "storage volume already attached")
    for cid in clients:
        pg.require(docker("inspect", "--format", "{{.State.Running}}", cid) == "false",
                   "storage still in use")
        attrs = json.loads(docker("inspect", "--format", "{{json .Config.Labels}}", cid))
        pg.require(attrs.get(LABEL) == state["id"] and attrs.get(ROLE) == "api", "shared storage volume")
    return name


def _copy(state: State, directory: Path, records: list[dict], importing: bool) -> None:
    image = state["images"]["api"]
    pg.require(bool(re.fullmatch("sha256:[0-9a-f]{64}", image)), "expected pinned Python image")
    volume = _volume(state, importing)
    store = f"type=volume,src={volume},dst=/store,volume-nocopy" + ("" if importing else ",readonly")
    media = f"type=bind,src={directory},dst=/media,bind-recursive=disabled" + (",readonly" if importing else "")
    # Send code separately from the JSON on stdin. This keeps the installer tree outside the container.
    code = "import base64, hashlib, json, os, stat, sys\nfrom pathlib import Path\n"
    code += "\n".join(inspect.getsource(fn) for fn in (_envelope, _read_file, _write_file, _transfer))
    code += "\n_transfer(*json.load(sys.stdin))"
    docker("run", "--rm", "-i", "--pull", "never", "--network", "none", "--read-only",
           "--security-opt", "no-new-privileges", "--cap-drop", "ALL", "--cap-add", "DAC_OVERRIDE",
           *(["--cap-add", "CHOWN"] if importing else []),
           "--mount", store, "--mount", media, "--entrypoint", "python", image, "-I", "-B", "-c", code,
           data=json.dumps([records, importing]).encode(), timeout=1800)


def _records(state: State, database_id: str) -> list[dict]:
    prefix(state)
    pg.require(bool(re.fullmatch("[0-9a-f]{64}", database_id)), "immutable database ID required")
    try:
        db = pg.inspect(database_id, state["id"])
        pg.require(db[-1] == database_id, "wrong database ID")
        pg.check(db)
        result = pg.docker(*db, *pg.PSQL, "-v", f"row_limit={MAX_RECORDS + 1}", sql=QUERY)
        records = [json.loads(line) for line in result.splitlines()]
        _validate_records(records)
        return records
    except Exception as exc:
        logging.getLogger(__name__).error("Cannot read management backup inventory: %s", type(exc).__name__)
        raise


def export_media(state: State, database_id: str, directory: Path) -> list[dict]:
    """Write into the caller's private, empty staging directory before atomic publication."""
    _directory(directory, [])
    records = _records(state, database_id)
    _copy(state, directory, records, importing=False)
    validate_media(directory, records)
    return records


def import_media(state: State, database_id: str, directory: Path, records: list[dict]) -> None:
    """Populate a new installation's unused storage before its first API startup."""
    validate_media(directory, records)
    pg.require(_records(state, database_id) == records, "restored database and media inventory differ")
    _copy(state, directory, records, importing=True)
