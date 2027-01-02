"""Cooperative single-host volume gateway: immutable bytes with one durable group catalog."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
import errno
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

from continuity_contract import Object, digest, fields, identifier, name, pattern, require
from continuity_live import mount_identity
from continuity_volume_media import publish, regular, sync, validate_name

Key = tuple[str, str]
Writes = dict[Key, bytes | None]
MAX_VALUE = 8 * 1024**2
MAX_BATCH = 64
LOG = logging.getLogger(__name__)


def validate_roots(roots: Object, empty: bool = False) -> None:
    require(isinstance(roots, dict) and 2 <= len(roots) <= 16, "expected 2 to 16 volumes")
    seen = set()
    for volume, descriptor in roots.items():
        name(volume)
        fields(descriptor, "mount mount_sha256")
        path = Path(descriptor["mount"])
        regular(path)
        pin = descriptor["mount_sha256"]
        require(pin == mount_identity(path, False) and pin not in seen, "mount identity drift")
        seen.add(pin)
        info = path.stat()
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "private volume required")
        if empty:
            require(not os.listdir(path), "writable empty target required")
        else:
            regular(path / "objects")
            require((path / "objects").is_dir(), "missing object directory")


def prepare(roots: Object) -> None:
    validate_roots(roots, True)
    for row in roots.values():
        path = Path(row["mount"])
        (path / "objects").mkdir(mode=0o700)
        sync(path)


def fetch(root: Object, sha: str) -> bytes:
    pattern(sha, "[a-f0-9]{64}")
    path = Path(root["mount"]) / "objects" / sha
    regular(path)
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "invalid blob")
        data = stream.read(MAX_VALUE + 1)
        require(len(data) <= MAX_VALUE and digest(data) == sha, "object checksum mismatch")
        return data


def save(root: Object, data: bytes) -> str:
    sha = digest(data)
    folder = Path(root["mount"]) / "objects"
    regular(folder)
    final = folder / sha
    if not os.path.lexists(final):
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as output:
            tmp = Path(output.name)
            try:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
                publish(tmp, final)
            except OSError as exc:
                if exc.errno != errno.EEXIST:
                    raise
                # The other writer of these identical bytes may not have synced the directory yet.
                sync(folder)
            finally:
                tmp.unlink(missing_ok=True)
    else:
        sync(folder)
    require(fetch(root, sha) == data, "object readback failed")
    return sha


def stage(roots: Object, rows: Writes) -> None:
    validate_roots(roots)
    for (volume, key), data in rows.items():
        validate_name(key)
        require(volume in roots, "unknown volume")
        if data is not None:
            require(isinstance(data, bytes) and len(data) <= MAX_VALUE, "invalid value")
            save(roots[volume], data)


def state(db: sqlite3.Connection, group_id: str) -> Object:
    row = db.execute("SELECT generation,roots,pending FROM catalog WHERE id=?", (group_id,)).fetchone()
    require(row is not None, "unknown group")
    return {"generation": row[0], "roots": json.loads(row[1]), "pending": json.loads(row[2]) if row[2] else None}


def apply(db: sqlite3.Connection, rows: Writes) -> None:
    for (volume, key), data in rows.items():
        if data is None:
            db.execute("DELETE FROM objects WHERE volume=? AND key=?", (volume, key))
        else:
            db.execute("INSERT OR REPLACE INTO objects VALUES (?,?,?,?)", (volume, key, digest(data), len(data)))


class Group:
    def __init__(self, catalog: Path, group_id: str) -> None:
        self.path = catalog
        self.id = identifier(group_id)
        regular(catalog.parent)
        info = catalog.parent.stat()
        require(info.st_uid == os.geteuid() and not info.st_mode & 0o022, "private catalog required")

    @classmethod
    def create(cls, catalog: Path, group_id: str, roots: Object) -> Group:
        group = cls(catalog, group_id)
        validate_roots(roots, True)
        require(all(not catalog.is_relative_to(row["mount"]) for row in roots.values()), "catalog on moving volume")
        os.close(os.open(catalog, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        prepare(roots)
        with group.transaction(True) as db:
            db.execute("CREATE TABLE catalog(id TEXT PRIMARY KEY,generation INTEGER,roots TEXT,pending TEXT)")
            db.execute("CREATE TABLE objects(volume TEXT,key TEXT,sha TEXT,size INTEGER,PRIMARY KEY(volume,key))")
            db.execute("INSERT INTO catalog VALUES (?,1,?,NULL)", (group_id, json.dumps(roots)))
        sync(catalog.parent)
        return group

    @contextmanager
    def transaction(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        regular(self.path)
        info = self.path.stat()
        require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077, "unsafe catalog")
        uri = self.path.as_uri() + ("?mode=rw" if write else "?mode=ro")
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=10)) as db, db:
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA synchronous=FULL")
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
        except sqlite3.Error as exc:
            LOG.error("Object catalog transaction failed: %s", type(exc).__name__)
            raise RuntimeError("catalog unavailable") from exc

    def describe(self) -> Object:
        with self.transaction() as db:
            return state(db, self.id)

    def read(self, keys: list[Key]) -> Writes:
        require(0 < len(keys) <= MAX_BATCH, "invalid read batch")
        pointers = {}
        with self.transaction() as db:
            roots = state(db, self.id)["roots"]
            for volume, key in keys:
                validate_name(key)
                require(volume in roots, "unknown volume")
                pointers[volume, key] = db.execute(
                    "SELECT sha FROM objects WHERE volume=? AND key=?", (volume, key),
                ).fetchone()
        validate_roots(roots)
        return {key: fetch(roots[key[0]], row[0]) if row else None for key, row in pointers.items()}

    def put(self, changes: Writes) -> None:
        rows = dict(changes)
        require(0 < len(rows) <= MAX_BATCH, "invalid write batch")
        for _ in range(8):
            before = self.describe()
            stage(before["roots"], rows)
            reject = False
            if before["pending"]:
                try:
                    stage(before["pending"]["roots"], rows)
                except (ValueError, OSError) as exc:
                    LOG.warning("Staging unavailable; retaining source (%s)", type(exc).__name__)
                    reject = True
            with self.transaction(True) as db:
                # A late request must restage on the new roots before it can commit.
                if state(db, self.id) != before:
                    continue
                if reject:
                    db.execute("UPDATE catalog SET pending=NULL WHERE id=?", (self.id,))
                apply(db, rows)
                return
        raise RuntimeError("too many concurrent catalog changes")
