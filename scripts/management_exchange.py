"""Verified transfer envelopes for the independent management installation."""
import base64
from datetime import datetime, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat
from typing import Any

from management_backup import read_manifest, require
from management_runtime import State

DOMAIN = b"management-transfer-v1\0"


def _encode(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _proof(body: State, key: str) -> str:
    decoded = base64.b64decode(key, validate=True)
    require(len(decoded) == 32 and base64.b64encode(decoded).decode() == key, "invalid recovery key format")
    return hmac.digest(decoded, DOMAIN + _encode(body), "sha256").hex()


def _unique(items: list[tuple[str, Any]]) -> State:
    require(len(items) == len(dict(items)), "duplicate field")
    return dict(items)


def _regular(path: Path, limit: int) -> bytes:
    info = path.lstat()
    require(path.is_absolute() and path.resolve() == path and stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1 and info.st_size <= limit, "expected a regular private file")
    with path.open("rb") as stream:
        require(os.path.samestat(info, os.fstat(stream.fileno())), "file changed")
        data = stream.read(limit + 1)
    require(len(data) == info.st_size, "file changed")
    return data


def read_key(path: Path, directory: Path) -> str:
    require(not path.resolve().is_relative_to(directory.resolve()), "key must be separate from the transfer")
    info = path.lstat()
    require(info.st_uid == os.geteuid() and not info.st_mode & 0o077, "private key file required")
    return _regular(path, 64).decode("ascii").strip()


def write_receipt(directory: Path, source: str, database: str, media: list[dict], key: str) -> str:
    body = {"format": "management-transfer-v1", "source": source, "database": database, "media": media}
    raw = _encode({**body, "proof": _proof(body, key)})
    with (directory / "transfer.json").open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()


def read_receipt(directory: Path, expected: str, source: str, key: str) -> State:
    raw = _regular(directory / "transfer.json", 2 * 1024 * 1024)
    require(hashlib.sha256(raw).hexdigest() == expected, "transfer digest mismatch")
    item = json.loads(raw, object_pairs_hook=_unique)
    require(isinstance(item, dict) and set(item) == {"format", "source", "database", "media", "proof"},
            "invalid transfer metadata")
    require(item["format"] == "management-transfer-v1" and item["source"] == source and
            bool(re.fullmatch("[a-f0-9]{32}", source)), "wrong transfer source")
    require(isinstance(item["database"], str) and bool(re.fullmatch("[a-f0-9]{64}", item["database"]))
            and isinstance(item["media"], list) and len(item["media"]) <= 2048, "invalid inventory")
    proof = item.pop("proof")
    require(isinstance(proof, str) and bool(re.fullmatch("[a-f0-9]{64}", proof))
            and hmac.compare_digest(_proof(item, key), proof), "recovery key or signed contents do not match")
    return item


def _exact(directory: Path, names: set[str]) -> None:
    require(directory.is_absolute() and directory.resolve() == directory and directory.is_dir()
            and {p.name for p in directory.iterdir()} == names, "unexpected transfer layout")


def verify(directory: Path, expected: str, source: str, key: str) -> tuple[State, State]:
    from management_media import validate_media

    _exact(directory, {"database", "media", "transfer.json"})
    _exact(directory / "database", {"manifest.json", "management.dump"})
    item = read_receipt(directory, expected, source, key)
    db = read_manifest(source, directory / "database", item["database"])
    date = db.get("created_at")
    require(isinstance(date, str), "missing origin time")
    instant = datetime.fromisoformat(str(date))
    require(instant.tzinfo is not None and instant <= datetime.now(timezone.utc), "invalid origin time")
    validate_media(directory / "media", item["media"])
    return item, db
