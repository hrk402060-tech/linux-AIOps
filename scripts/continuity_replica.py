"""Synchronous journal and incremental replay for enrolled, bounded business records."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import closing, contextmanager
import json
import logging
import os
from pathlib import Path
import sqlite3
import stat

from continuity_contract import Object, digest, encode, identifier, pattern, require, unique
import continuity_gate as gate
from continuity_volume_media import regular, sync


def path(root: Path, site: str) -> Path:
    return root / (identifier(site) + ".db")


@contextmanager
def database(file: Path, write: bool = False) -> Iterator[sqlite3.Connection]:
    regular(file)
    info = file.stat()
    require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1
            and not info.st_mode & 0o077, "unsafe database")
    try:
        with closing(sqlite3.connect(file.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                                     timeout=5, uri=True)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
    except sqlite3.Error as exc:
        logging.getLogger(__name__).error("Continuity database failed: %s", type(exc).__name__)
        raise RuntimeError("journal unavailable") from exc


def marker(stream: str, seq: int, values: Object) -> str:
    raw = encode([identifier(stream), seq, values])
    require(len(raw) <= 16 * 1024**2 and len(values) <= 50000, "dataset exceeds limits")
    return digest(raw)


def initialize(root: Path, stream: str, primary: str, standby: str) -> None:
    require(len({identifier(uid) for uid in (stream, primary, standby)}) == 3, "identity overlap")
    gate.initialize(root, primary)
    for site in (primary, standby, "journal"):
        file = root / "journal.db" if site == "journal" else path(root, site)
        os.close(os.open(file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with database(file, True) as db:
            db.execute("CREATE TABLE head (stream TEXT,site TEXT,seq INTEGER,sha TEXT)")
            db.execute("INSERT INTO head VALUES (?,?,0,?)", (stream, site, marker(stream, 0, {})))
            if site == "journal":
                db.execute("CREATE TABLE changes(seq INTEGER PRIMARY KEY,prev TEXT,sha TEXT,payload TEXT,checksum TEXT)")
            else:
                db.execute("CREATE TABLE records(key TEXT PRIMARY KEY, value TEXT)")
    with (root / "routes.map").open("xb") as out:
        out.write(b"app primary\n")
        out.flush()
        os.fsync(out.fileno())
    sync(root)


def head(db: sqlite3.Connection, stream: str, site: str) -> tuple[int, str]:
    row, = db.execute("SELECT stream,site,seq,sha FROM head")
    require(row[0] == stream and row[1] == site, "wrong replica")
    return row[2], row[3]


def snapshot(db: sqlite3.Connection, stream: str, site: str) -> Object:
    seq, sha = head(db, stream, site)
    values = dict(db.execute("SELECT key,value FROM records LIMIT 50001"))
    require(marker(stream, seq, values) == sha, "site data drift")
    return {"values": values, "checkpoint": seq, "marker_sha256": sha}


def read(root: Path, stream: str, site: str) -> Object:
    gate.private(root)
    with database(path(root, site)) as db:
        return snapshot(db, stream, site)


def validate(changes: Object) -> None:
    require(isinstance(changes, dict) and 1 <= len(changes) <= 64 and len(encode(changes)) <= 65536,
            "invalid delta")
    for key, value in changes.items():
        pattern(key, "[A-Za-z0-9._:-]{1,128}")
        require(value is None or isinstance(value, str), "invalid record")


def apply(db: sqlite3.Connection, changes: Object) -> None:
    validate(changes)
    for key, value in changes.items():
        if value is None:
            db.execute("DELETE FROM records WHERE key=?", (key,))
        else:
            db.execute("INSERT OR REPLACE INTO records VALUES (?,?)", (key, value))


def tip(root: Path, stream: str, checkpoint: int, anchor: str) -> tuple[int, str]:
    with database(root / "journal.db") as journal:
        seq, sha = head(journal, stream, "journal")
        require(checkpoint <= seq, "unreachable checkpoint")
        baseline = marker(stream, 0, {}) if not checkpoint else journal.execute(
            "SELECT sha FROM changes WHERE seq=?", (checkpoint,),
        ).fetchone()[0]
        require(anchor == baseline and seq == gate.owner(root)["checkpoint"], "journal authority mismatch")
        return seq, sha


def write(root: Path, stream: str, site: str, generation: int, changes: Object) -> int:
    changes = dict(changes)
    validate(changes)
    with gate.writer(root, site, generation) as seq:
        with database(path(root, site), True) as db:
            seen = snapshot(db, stream, site)
            require(seen["checkpoint"] + 1 == seq, "checkpoint gap")
            apply(db, changes)
            sha = marker(stream, seq, dict(db.execute("SELECT key,value FROM records LIMIT 50001")))
            old = seen["marker_sha256"]
            payload = encode(changes).decode()
            checksum = digest(encode([stream, seq, old, sha, payload]))
            # Persist the authoritative delta first. An incomplete site commit can only be recovered from it.
            with database(root / "journal.db", True) as journal:
                require(head(journal, stream, "journal") == (seq - 1, old), "journal gap")
                journal.execute("INSERT INTO changes VALUES (?,?,?,?,?)", (seq, old, sha, payload, checksum))
                journal.execute("UPDATE head SET seq=?,sha=?", (seq, sha))
            db.execute("UPDATE head SET seq=?,sha=?", (seq, sha))
        return seq


def follow(root: Path, stream: str, site: str) -> int:
    """Caller serializes promotion and replay with the gateway lock."""
    gate.private(root)
    with database(path(root, site), True) as db, database(root / "journal.db") as journal:
        cursor = snapshot(db, stream, site)
        seq, sha = cursor["checkpoint"], cursor["marker_sha256"]
        rows = journal.execute("SELECT seq,prev,sha,payload,checksum FROM changes WHERE seq>? ORDER BY seq", (seq,))
        for number, previous, updated, payload, checksum in rows:
            require(number == seq + 1 and sha == previous
                    and checksum == digest(encode([stream, number, previous, updated, payload])), "bad delta")
            apply(db, json.loads(payload, object_pairs_hook=unique))
            seq, sha = number, updated
            require(seq - cursor["checkpoint"] <= 10000, "replay limit")
        require(head(journal, stream, "journal") == (seq, sha), "journal gap")
        db.execute("UPDATE head SET seq=?,sha=?", (seq, sha))
        snapshot(db, stream, site)
        return seq - cursor["checkpoint"]
